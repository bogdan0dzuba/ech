import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { SiteEditField, SiteEditItem, SiteEditState } from "../api/types";
import { useSessionOptional } from "../auth/session";
import { readableSite } from "../domain";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead } from "../ui/kit";
import { editErrorText, editReason, EVENT, FIELD, isBusy, STATUS } from "./siteEditModel";

const POLL_MS = 4000;

function EditCard({ item, owner, enabled, busy, onAct }: { item: SiteEditItem; owner: boolean; enabled: boolean; busy: boolean; onAct: (kind: "approve" | "reject" | "rollback" | "check", item: SiteEditItem) => void }) {
  const st = STATUS[item.status];
  const reason = editReason(item);
  return (
    <li className="card stack" data-edit={item.id} data-status={item.status}>
      <div className="panel-title">
        <strong>{FIELD[item.field]}</strong>
        <Badge tone={st.tone}>{st.label}</Badge>
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        {item.post_url}
      </p>
      <div className="grid-2 small">
        <div>
          <div className="muted">Было</div>
          <div data-testid="edit-before">{item.before || "пусто"}</div>
        </div>
        <div>
          <div className="muted">Станет</div>
          <div data-testid="edit-after">
            <strong>{item.after}</strong>
          </div>
        </div>
      </div>
      {reason && <p className="small" data-testid="edit-reason">{reason}</p>}
      {item.status === "proposed" && (
        <p className="small muted">
          Сайт пока не менялся. Согласие действует до {fmtDate(item.expires_at)}.
          {!enabled ? " Безопасная правка выключена: включите ее, чтобы согласовать." : ""}
        </p>
      )}
      {owner && (
        <div className="row">
          {item.can_approve && (
            <button className="btn primary" disabled={busy || !enabled} onClick={() => onAct("approve", item)}>
              Согласовать и записать на сайт
            </button>
          )}
          {item.can_reject && (
            <button className="btn" disabled={busy} onClick={() => onAct("reject", item)}>
              Отклонить
            </button>
          )}
          {item.can_rollback && (
            <button className="btn" disabled={busy} onClick={() => onAct("rollback", item)}>
              Откатить
            </button>
          )}
          {item.can_check && (
            <button className="btn" disabled={busy} onClick={() => onAct("check", item)}>
              Проверить
            </button>
          )}
        </div>
      )}
    </li>
  );
}

export default function SiteEdit() {
  const api = useApi();
  const session = useSessionOptional();
  const owner = !!session && session.state.status === "ready" && isOwner(session.state.me);
  const alive = useRef(true);
  const [view, setView] = useState<{ status: "loading" } | { status: "error"; error: Error } | { status: "ready"; data: SiteEditState }>({ status: "loading" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // согласие дают на сайт, который видят: сменился адрес, галочка снимается сама
  const [agreed, setAgreed] = useState<string | null>(null);
  const [pub, setPub] = useState("");
  const [field, setField] = useState<SiteEditField>("title");
  const [value, setValue] = useState("");

  const load = useCallback(
    () =>
      api.getSiteEdit().then(
        (data) => alive.current && setView({ status: "ready", data }),
        (e) => alive.current && setView({ status: "error", error: e as Error }),
      ),
    [api],
  );

  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
    };
  }, [load]);

  const data = view.status === "ready" ? view.data : null;
  const working = !!data?.edits.some((e) => isBusy(e.status));
  useEffect(() => {
    if (!working) return;
    const timer = setTimeout(() => void load(), POLL_MS);
    return () => clearTimeout(timer);
  }, [working, view, load]);

  async function act<T>(fn: () => Promise<T>, after?: () => void) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      after?.();
      await load();
    } catch (e) {
      if (alive.current) setError(editErrorText(e));
      await load();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  function onAct(kind: "approve" | "reject" | "rollback" | "check", item: SiteEditItem) {
    const call = {
      approve: () => api.approveSiteEdit(item.id, item.before_sha),
      reject: () => api.rejectSiteEdit(item.id),
      rollback: () => api.rollbackSiteEdit(item.id),
      check: () => api.checkSiteEdit(item.id),
    }[kind];
    void act(call);
  }

  const site = data?.site_url ?? "";
  const shown = readableSite(site);
  const confirm = !!site && agreed === site;
  const posts = data?.posts ?? [];
  const chosen = pub || posts[0]?.publication_id || "";
  const max = data ? (field === "title" ? data.limits.title_max : data.limits.excerpt_max) : 0;

  return (
    <>
      <PageHead
        title="Безопасная правка"
        sub="Исправляем заголовок и краткое описание записей, опубликованных Echo AI на вашем сайте WordPress: только по вашему разрешению, с предпросмотром, проверкой после записи и откатом."
      />
      {view.status === "loading" && <LoadingBlock rows={4} />}
      {view.status === "error" && <ErrorState title="Не удалось загрузить страницу" hint={errorText(view.error)} onRetry={() => void load()} />}
      {data && (
        <div className="stack-lg">
          {error && <Banner kind="crit">{error}</Banner>}
          {!data.available ? (
            <EmptyState
              title="Безопасная правка пока недоступна"
              action={
                <Link className="btn primary" to="/connect">
                  Открыть «Подключения»
                </Link>
              }
            >
              {data.reason === "no_site" && "Сначала сохраните адрес сайта."}
              {data.reason === "not_wordpress" && "Правка работает только с сайтом на WordPress."}
              {data.reason === "no_access" && "Подключите доступ к WordPress с ролью «Автор»: через него мы читаем и правим только записи, которые опубликовали сами."}
              {!data.reason && "Нет данных."}
            </EmptyState>
          ) : (
            <section className="card stack" aria-labelledby="se-perm">
              <div className="panel-title">
                <h2 id="se-perm" style={{ fontSize: 18 }}>
                  Разрешение
                </h2>
                <Badge tone={data.enabled ? "ok" : undefined}>{data.enabled ? "Включено" : "Выключено"}</Badge>
              </div>
              <p className="small">{data.note}</p>
              <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
                <li>Меняются только заголовок и краткое описание записей, которые опубликовал Echo AI. Страницы, меню, тема и плагины не затрагиваются.</li>
                <li>Каждая правка идет через предпросмотр «было / станет» и ждет вашего согласия. Ничего не пишется на сайт без него.</li>
                <li>После записи мы читаем запись и сверяем. Если что-то не сошлось, прежнее значение возвращается.</li>
                <li>Не больше {data.limits.per_day} правок в сутки, сегодня записано: {data.limits.used_today}. Откатить можно в любой момент, пока поле не меняли после нас.</li>
              </ul>
              {!owner && <Banner kind="info">Включает и согласует правки только владелец клиента.</Banner>}
              {owner && !data.enabled && (
                <div className="stack">
                  <label className="row small">
                    <input type="checkbox" checked={confirm} onChange={(e) => setAgreed(e.target.checked ? site : null)} /> Я разрешаю Echo AI менять на сайте {shown} заголовок и краткое описание записей, опубликованных Echo AI, после моего согласия на каждую правку
                  </label>
                  <div className="row">
                    <button className="btn primary" disabled={busy || !confirm} onClick={() => {
                      setAgreed(null);
                      void act(() => api.setSiteEditEnabled(true, site));
                    }}>
                      Включить безопасную правку
                    </button>
                  </div>
                </div>
              )}
              {owner && data.enabled && (
                <div className="row">
                  <button className="btn" disabled={busy} onClick={() => void act(() => api.setSiteEditEnabled(false))}>
                    Выключить
                  </button>
                  <span className="small muted">Открытые предложения будут сняты. Уже сделанные правки можно откатить.</span>
                </div>
              )}
            </section>
          )}

          {data.available && owner && data.enabled && (
            <section className="card stack" aria-labelledby="se-new">
              <h2 id="se-new" style={{ fontSize: 18 }}>
                Новая правка
              </h2>
              {posts.length === 0 ? (
                <p className="small muted">Опубликованных нами записей на этом сайте пока нет: править нечего.</p>
              ) : (
                <form
                  className="stack"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void act(() => api.proposeSiteEdit({ publication_id: chosen, field, value }), () => setValue(""));
                  }}
                >
                  <label className="stack small">
                    Запись
                    <select value={chosen} onChange={(e) => setPub(e.target.value)}>
                      {posts.map((p) => (
                        <option key={p.publication_id} value={p.publication_id}>
                          {p.article_title} ({p.url})
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="stack small">
                    Что менять
                    <select value={field} onChange={(e) => setField(e.target.value as SiteEditField)}>
                      <option value="title">{FIELD.title}</option>
                      <option value="excerpt">{FIELD.excerpt}</option>
                    </select>
                  </label>
                  <label className="stack small">
                    Новое значение (до {max} знаков, одна строка, без тегов)
                    <textarea rows={2} value={value} maxLength={max} onChange={(e) => setValue(e.target.value)} />
                  </label>
                  <div className="row">
                    <button className="btn primary" type="submit" disabled={busy || !value.trim() || !chosen}>
                      Показать предпросмотр
                    </button>
                    <span className="small muted">Сайт будет только прочитан, ничего не изменится.</span>
                  </div>
                </form>
              )}
            </section>
          )}

          {data.edits.length > 0 && (
            <section className="stack" aria-labelledby="se-list">
              <h2 id="se-list" style={{ fontSize: 18 }}>
                Правки
              </h2>
              {working && <Banner kind="info">Идет работа на сайте. Страница обновится сама.</Banner>}
              <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>
                {data.edits.map((e) => (
                  <EditCard key={e.id} item={e} owner={owner} enabled={data.enabled} busy={busy} onAct={onAct} />
                ))}
              </ul>
            </section>
          )}

          {data.journal.length > 0 && (
            <details className="card">
              <summary>Журнал ({data.journal.length})</summary>
              <ul className="stack small" style={{ listStyle: "none", padding: 0, margin: "12px 0 0" }}>
                {data.journal.map((j, i) => (
                  <li key={i} data-action={j.action}>
                    {fmtDate(j.at)}: {EVENT[j.action] ?? j.action}
                    {j.outcome === "error" || j.outcome === "refused" ? <span className="muted"> ({j.outcome === "error" ? "ошибка" : "отказ"})</span> : null}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </>
  );
}
