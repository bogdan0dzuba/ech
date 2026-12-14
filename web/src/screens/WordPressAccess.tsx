import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { WordPressAccess as Access } from "../api/types";
import { useMe } from "../auth/session";
import { wordpressErrorText, wordpressReasonText } from "../errors";
import { isOwner } from "../roles";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";

type Load = { status: "loading" } | { status: "failed"; message: string } | { status: "ready"; data: Access };

const REMOTE_OK = "Пароль приложения удален на сайте и у нас.";
const REMOTE_MANUAL = "У нас пароль удален. Отзовите пароль приложения в профиле пользователя WordPress (раздел Application Passwords).";

/**
 * Блок «Доступ к сайту на WordPress»: пароль приложения хранится у нас в зашифрованном виде.
 * Владелец подключает, проверяет, заменяет и отключает; остальные участники видят только статус.
 * Пароль живет в состоянии формы только до отправки: после нее поле очищается всегда, пароль никуда больше не пишется.
 */
export function WordPressAccess({ compact = false }: { compact?: boolean }) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me);
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [path, setPath] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const fetchState = useCallback(() => {
    api.getWordPressAccess().then(
      (data) => alive.current && setLoad({ status: "ready", data }),
      (e) => alive.current && setLoad({ status: "failed", message: wordpressErrorText(e) }),
    );
  }, [api]);
  useEffect(() => {
    fetchState();
  }, [fetchState]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const input = { username: username.trim(), app_password: password, path: path.trim() };
    setPassword(""); // стираем сразу: и при успехе, и при ошибке
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const data = await api.saveWordPressAccess(input);
      if (!alive.current) return;
      setLoad({ status: "ready", data });
      setFormOpen(false);
      setUsername("");
      setPath("");
    } catch (err) {
      if (alive.current) setError(wordpressErrorText(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function check() {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const data = await api.checkWordPressAccess();
      if (alive.current) setLoad({ status: "ready", data });
    } catch (err) {
      if (alive.current) setError(wordpressErrorText(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.disconnectWordPress();
      if (!alive.current) return;
      setNote(r.remote_revoked ? REMOTE_OK : REMOTE_MANUAL);
      setConfirm(false);
      setFormOpen(false);
      fetchState();
    } catch (err) {
      if (alive.current) setError(wordpressErrorText(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const data = load.status === "ready" ? load.data : null;
  const live = data?.status === "connected" || data?.status === "action_required";
  const showForm = owner && data !== null && (!live || formOpen);

  return (
    <section className="card stack" aria-labelledby="wp-h">
      <div className="panel-title">
        <h2 id="wp-h" style={{ fontSize: 18 }}>
          Доступ к сайту на WordPress
        </h2>
        {data && data.status === "connected" && <Badge tone="ok">Подключено</Badge>}
        {data && data.status === "action_required" && <Badge tone="warn">Нужно действие</Badge>}
        {data && data.status === "revoked" && <Badge>Отозвано</Badge>}
        {data && data.status === "not_connected" && <Badge>Не подключено</Badge>}
      </div>

      {load.status === "loading" && <LoadingBlock rows={1} label="Проверяем состояние доступа" />}
      {load.status === "failed" && (
        <Banner kind="crit">
          {load.message}{" "}
          <button className="btn sm" onClick={() => { setLoad({ status: "loading" }); fetchState(); }}>
            Повторить
          </button>
        </Banner>
      )}

      {data && (
        <>
          {!compact && !live && (
            <p className="small muted">
              Чтобы публиковать утвержденные вами статьи, нам нужен отдельный пароль приложения WordPress. Основной пароль сюда не вводите. Пароль хранится у нас в зашифрованном виде, вы можете отключить его в любой момент. Заведите отдельного пользователя
              WordPress с ролью «Автор»: прав минимум, для публикации достаточно. Роль «Редактор» тоже подойдет и включает автоматическую сверку после сбоя связи. Администратора мы не принимаем.
            </p>
          )}

          {live && (
            <dl className="stack small" style={{ margin: 0 }}>
              <div><dt className="muted">Сайт</dt><dd style={{ margin: 0 }}>{data.site_url ?? "нет данных"}</dd></div>
              <div><dt className="muted">Логин WordPress</dt><dd style={{ margin: 0 }}>{data.username ?? "нет данных"}</dd></div>
              <div><dt className="muted">Последняя проверка</dt><dd style={{ margin: 0 }}>{fmtDate(data.checked_at)}</dd></div>
            </dl>
          )}

          {data.status === "connected" && (
            <p className="small muted">
              {data.can_reconcile
                ? "Права Редактора: автоматическая сверка включена."
                : "Права Автора: публикация есть, автоматической сверки после сбоя связи нет, спорные случаи решает человек."}
            </p>
          )}

          {data.status === "action_required" && (
            <Banner kind="warn">{wordpressReasonText(data.reason) ?? "Доступ перестал работать. Проверьте его или замените пароль приложения."}</Banner>
          )}
          {data.status === "revoked" && wordpressReasonText(data.reason) && <Banner kind="info">{wordpressReasonText(data.reason)}</Banner>}
          {note && <Banner kind="info">{note}</Banner>}
          {error && <Banner kind="crit">{error}</Banner>}

          {!owner && <p className="small muted">Подключение доступа к WordPress меняет только владелец клиента.</p>}

          {owner && live && !confirm && (
            <div className="row">
              <button className="btn" onClick={() => void check()} disabled={busy}>
                {busy ? "Проверяем…" : "Проверить доступ"}
              </button>
              {!formOpen && (
                <button className="btn" onClick={() => { setFormOpen(true); setError(null); setNote(null); }} disabled={busy}>
                  Заменить пароль
                </button>
              )}
              <button className="btn danger" onClick={() => setConfirm(true)} disabled={busy}>
                Отключить
              </button>
            </div>
          )}
          {owner && confirm && (
            <Banner kind="warn">
              <b>Отключить доступ к WordPress?</b> Мы сотрем сохраненный пароль и попробуем удалить его на сайте. Публикации на сайт остановятся, пока вы не подключите доступ снова.
              <span className="row" style={{ marginTop: 10 }}>
                <button className="btn danger sm" onClick={() => void disconnect()} disabled={busy}>
                  {busy ? "Отключаем…" : "Да, отключить"}
                </button>
                <button className="btn ghost sm" onClick={() => setConfirm(false)} disabled={busy}>
                  Не отключать
                </button>
              </span>
            </Banner>
          )}

          {showForm && (
            <form className="stack" onSubmit={(e) => void submit(e)} autoComplete="off" aria-label="Пароль приложения WordPress">
              <div className="field">
                <label htmlFor="wp-user">Логин WordPress</label>
                <input id="wp-user" className="input" value={username} onChange={(e) => setUsername(e.target.value)} maxLength={60} autoComplete="off" spellCheck={false} />
              </div>
              <div className="field">
                <label htmlFor="wp-pass">Пароль приложения</label>
                <input id="wp-pass" className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} maxLength={64} autoComplete="off" spellCheck={false} />
                <p className="hint">24 буквы и цифры группами по 4. Не отправляйте этот пароль в почту и мессенджеры, в том числе нам.</p>
              </div>
              <details>
                <summary>WordPress в подкаталоге?</summary>
                <div className="field">
                  <label htmlFor="wp-path">Подкаталог, например /blog</label>
                  <input id="wp-path" className="input" value={path} onChange={(e) => setPath(e.target.value)} maxLength={100} autoComplete="off" spellCheck={false} placeholder="/blog" />
                </div>
              </details>
              <div className="row">
                <button className="btn primary" type="submit" disabled={busy || !username.trim() || !password.trim()}>
                  {busy ? "Проверяем…" : "Проверить и сохранить"}
                </button>
                {formOpen && live && (
                  <button className="btn ghost" type="button" disabled={busy} onClick={() => { setFormOpen(false); setPassword(""); }}>
                    Отмена
                  </button>
                )}
              </div>
            </form>
          )}
        </>
      )}
    </section>
  );
}
