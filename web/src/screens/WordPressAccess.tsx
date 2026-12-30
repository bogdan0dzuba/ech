import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type WordPressAccess as Access } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { WORDPRESS_SILENT, wordpressErrorText, wordpressReasonText, wordpressReturnText } from "../errors";
import { isConnectionChanged } from "../expectedSite";
import { noteError } from "../lastError";
import { decides, isOwner, isTeam } from "../roles";
import { ConfirmOff } from "../ui/ConfirmOff";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";
import { wordpressAiTask } from "../setupTasks";
import { useAsked } from "../ui/useAsked";
import { useAlive } from "../ui/useAlive";
import { CopyForAi } from "./CopyForAi";
import { OldPostsConsent } from "./OldPostsConsent";
import { StepHead } from "./SetupSteps";

type Load = { status: "loading" } | { status: "failed"; message: string } | { status: "ready"; data: Access };

const REMOTE_OK = "Пароль приложения удален на сайте и у нас.";
const REMOTE_MANUAL = "У нас пароль удален. Отзовите пароль приложения в профиле пользователя WordPress (раздел Application Passwords).";

/** Коды, после которых кнопка не поможет и сразу открывается ручной ввод: способа на сайте нет или он у нас не настроен. */
const MANUAL_ONLY = new Set(["no_authorize", "not_configured", "oauth_failed"]);
/** Временные сбои: кнопка остается, просим повторить позже. */
const LATER = new Set(["network", "resolve", "unexpected", "busy"]);
/** Адрес сайта не подошел: подсказка про адрес, обе возможности (кнопка и ручной ввод) остаются. */
const ADDRESS = new Set(["url", "tls", "redirect"]);

function startErrorText(err: unknown): string {
  const text = wordpressErrorText(err);
  const code = err instanceof ApiRequestError ? err.code : "";
  if (LATER.has(code)) return /позже|через 10 секунд/.test(text) ? text : `${text} Повторите позже.`;
  if (ADDRESS.has(code)) return `${text} Проверьте адрес сайта на шаге «Сайт» или подключите доступ вручную.`;
  return text;
}

/** Пока шел запрос, подключение изменили в другом окне: показать то, что действует на самом деле (Issue #1206). */
const CHANGED = new Set(["superseded", "site_changed", "not_connected", "owner_only"]);
const isChanged = (err: unknown) => err instanceof ApiRequestError && CHANGED.has(err.code);

/** Можно ли исправлять записи, которые создали не мы (Issue #1590). Видит только команда: клиенту заданий не показываем. */
function OldPosts({ open, all, owner, plugin }: { open: boolean; all: boolean; owner: boolean; plugin: string }) {
  if (all) return <p className="small muted">Старые записи сайта открыты для правки.</p>;
  // проверка и отключение доступа только у владельца проекта
  const [press, off] = owner ? ["Вы нажимаете", "отключите доступ"] : ["Владелец проекта нажимает", "владелец проекта отключает доступ"];
  return (
    <details className="small">
      <summary>{open ? "Старые записи открыты, но объединять похожие статьи плагин еще не разрешает. Как разрешить" : "Старые записи сайта закрыты для правки. Как открыть"}</summary>
      <ol>
        <li>Администратор сайта ставит <a href={plugin}>новую версию плагина Echo AI Connect</a> поверх прежней: «Плагины», «Добавить», «Загрузить плагин».</li>
        <li>В админке сайта открывает «Настройки», «Echo AI Connect», ставит отметку «Разрешить Echo AI исправлять старые записи сайта» и нажимает «Сохранить отметку».</li>
        <li>{press} в этой карточке «Проверить доступ».</li>
      </ol>
      <p>С отметкой Echo AI и сам улучшает заголовки слабых записей. Выключить это можно здесь же, в «Подключениях».</p>
      <p>Отметки там нет или рядом с ней другой логин: доступ выдан без кнопки плагина. Тогда {off} в этой карточке, а клиент подключает сайт заново по ссылке: отметка есть в окне «Разрешить».</p>
    </details>
  );
}

/** Что блок сказал после последнего действия и открыт ли ручной ввод. Паролей здесь нет. */
export interface WordPressSaid {
  note?: string | null;
  returned?: { ok: boolean; text: string } | null;
  formOpen?: boolean;
}

/** Подкаталог установки из адреса сохраненного доступа (https://хост/blog даст /blog), чтобы заменить доступ на том же адресе. */
function pathOf(siteUrl: string | null): string {
  try {
    return siteUrl ? new URL(siteUrl).pathname.replace(/\/+$/, "") : "";
  } catch {
    return "";
  }
}

/**
 * Блок «Доступ к сайту на WordPress»: основной путь кнопка «Разрешить доступ на сайте» (встроенная страница WordPress,
 * пароль приходит на сервер и в кабинет не попадает), запасной ручной ввод. До подключения два шага «как в панели»
 * (пользователь «Автор», кнопка) и «Скопировать задание»: задание готовит сайт и заводит «Автора», но паролей не создает
 * и не принимает (setupTasks.wordpressAiTask, Issue #670). Доступ хранится у нас в зашифрованном виде.
 * Владелец подключает, проверяет, заменяет и отключает; остальные участники видят только статус.
 * Пароль ручного ввода живет в состоянии формы только до отправки: после нее поле очищается всегда, пароль никуда больше не пишется.
 * onChange: доступ сохранили, проверили или отключили, соседние блоки экрана перечитывают свое.
 * said: что сказано после последнего действия, хранит экран: блок переезжает по экрану вместе со статусом, а просьба
 * отозвать пароль на сайте и причина отказа пропасть не должны (№1206).
 * Возврат с сайта: ?wordpress=<ok или код ошибки> показывается один раз и убирается из адреса.
 */
export function WordPressAccess({ onChange, said }: { onChange?: () => void; said?: { current: WordPressSaid } }) {
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const siteUrl = me.site?.url ?? null;
  const owner = isOwner(me);
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [path, setPath] = useState("");
  const own = useRef<WordPressSaid>({});
  const kept = said ?? own;
  const [formOpen, setFormOpen] = useState(kept.current.formOpen ?? false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState(kept.current.note ?? null);
  const [returned, setReturned] = useState(kept.current.returned ?? null);
  const [params, setParams] = useSearchParams();
  const alive = useAlive();

  useEffect(() => {
    kept.current = { note, returned, formOpen };
  }, [kept, note, returned, formOpen]);

  // Номер показанного состояния: чтение, начатое до сохранения или нового чтения, его не затирает
  const shown = useRef(0);
  const put = useCallback((next: Load) => {
    shown.current += 1;
    setLoad(next);
  }, []);
  const fetchState = useCallback(() => {
    const mine = ++shown.current;
    const actual = () => alive.current && mine === shown.current;
    api.getWordPressAccess().then(
      (data) => actual() && put({ status: "ready", data }),
      (e) => actual() && put({ status: "failed", message: wordpressErrorText(e) }),
    );
  }, [api, put]);
  useEffect(() => {
    fetchState();
  }, [fetchState]);
  // Возврат со страницы «Разрешить»: код результата без пароля, показываем и убираем из адреса.
  useEffect(() => {
    const code = params.get("wordpress");
    if (code === null) return;
    const r = wordpressReturnText(code);
    if (!r.ok) noteError(code);
    setReturned(r);
    if (MANUAL_ONLY.has(code)) setFormOpen(true);
    kept.current = { returned: r, formOpen: MANUAL_ONLY.has(code) }; // экран может переставить блок в этом же обновлении
    const rest = new URLSearchParams(params);
    rest.delete("wordpress");
    setParams(rest, { replace: true });
  }, [kept, params, setParams]);

  async function authorize(sub: string) {
    setBusy(true);
    setError(null);
    setNote(null);
    setReturned(null);
    try {
      const r = await api.authorizeWordPress({ path: sub });
      window.location.assign(r.authorize_url); // дальше клиент на своем сайте; возврат придет на этот экран с ?wordpress=
    } catch (err) {
      if (!alive.current) return;
      setError(startErrorText(err));
      if (err instanceof ApiRequestError && MANUAL_ONLY.has(err.code)) setFormOpen(true);
      setBusy(false);
    }
  }

  /** Принятый доступ сам называет неизвестный движок сайта (№1206): кабинет перечитывает его, а не живет по старому. */
  function learned() {
    if (me.site?.engine === "unknown") void refreshQuiet().catch(() => undefined);
  }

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
      put({ status: "ready", data });
      learned();
      onChange?.();
      setFormOpen(false);
      setUsername("");
      setPath("");
    } catch (err) {
      if (!alive.current) return;
      setError(wordpressErrorText(err));
      if (isChanged(err)) fetchState();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function check() {
    setBusy(true);
    setError(null);
    setNote(null);
    setReturned(null);
    try {
      const { problem, ...data } = await api.checkWordPressAccess();
      if (!alive.current) return;
      put({ status: "ready", data });
      if (problem) setError(WORDPRESS_SILENT);
      // нажатие без единого слова не отличить от сбоя (№1206, замечание 52); отказ виден ниже своим текстом
      else if (data.status === "connected") setNote("Проверили только что: доступ работает.");
      learned();
      onChange?.();
    } catch (err) {
      if (!alive.current) return;
      setError(wordpressErrorText(err));
      if (isChanged(err)) fetchState();
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const r = await api.disconnectWordPress(data?.version);
      const done = r.remote_revoked ? REMOTE_OK : REMOTE_MANUAL;
      kept.current = { note: done }; // и когда блок уже переехал: пароль на сайте может остаться действующим
      if (!alive.current) return;
      setNote(done);
      setConfirm(false);
      setFormOpen(false);
      fetchState();
      onChange?.();
    } catch (err) {
      if (!alive.current) return;
      setError(wordpressErrorText(err));
      if (isConnectionChanged(err)) {
        setConfirm(false);
        fetchState();
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const data = load.status === "ready" ? load.data : null;
  const [confirm, setConfirm] = useAsked(data?.version);
  const live = data?.status === "connected" || data?.status === "action_required";
  const showForm = owner && data !== null && formOpen;

  return (
    <section className="card stack" aria-labelledby="wp-h">
      <div className="panel-title">
        <h2 id="wp-h">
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
                ? "Права на сверку чужих записей есть: после сбоя связи сверка идет автоматически."
                : "Права Автора: публикация есть, после сбоя связи спорные случаи проверяет человек."}
            </p>
          )}
          {data.status === "connected" && isTeam(me) && <OldPosts open={data.can_reconcile} all={data.can_retire} owner={owner} plugin={api.sitePluginUrl()} />}
          {data.status === "connected" && owner && !me.support && <OldPostsConsent key={`${data.username} ${data.site_url} ${data.can_reconcile}`} may={decides(me)} />}

          {data.status === "action_required" && (
            <Banner kind="warn">{wordpressReasonText(data.reason) ?? "Доступ перестал работать. Проверьте его или замените пароль приложения."}</Banner>
          )}
          {data.status === "revoked" && wordpressReasonText(data.reason) && <Banner kind="info">{wordpressReasonText(data.reason)}</Banner>}
          {note && <Banner kind="info">{note}</Banner>}
          {returned && <Banner kind={returned.ok ? "info" : "crit"}>{returned.text}</Banner>}
          {error && <Banner kind="crit">{error}</Banner>}

          {!owner && <p className="small muted">Подключение доступа к WordPress меняет только владелец клиента.</p>}

          {owner && live && !confirm && (
            <div className="row">
              <button className="btn" onClick={() => void check()} disabled={busy}>
                {busy ? "Проверяем…" : "Проверить доступ"}
              </button>
              <button className="btn" onClick={() => void authorize(pathOf(data.site_url))} disabled={busy}>
                Разрешить доступ заново
              </button>
              {!formOpen && (
                <button className="btn ghost" onClick={() => { setFormOpen(true); setError(null); setNote(null); setReturned(null); }} disabled={busy}>
                  Заменить вручную
                </button>
              )}
              <button className="btn danger" onClick={() => setConfirm(true)} disabled={busy}>
                Отключить
              </button>
            </div>
          )}
          {owner && confirm && (
            <ConfirmOff busy={busy} onYes={() => void disconnect()} onNo={() => setConfirm(false)}>
              <b>Отключить доступ к WordPress?</b> Мы сотрем сохраненный пароль и попробуем удалить его на сайте. Публикации на сайт остановятся, пока вы не подключите доступ снова.
            </ConfirmOff>
          )}

          {owner && !live && !confirm && (
            <div className="stack">
              {siteUrl && <CopyForAi text={wordpressAiTask(siteUrl)}>Подготовит сайт и заведет пользователя «Автор». Паролей в задании нет, пароль приложения создаете вы.</CopyForAi>}
              <ol className="steps">
                <li className="step" data-step="wp-author">
                  <StepHead n={1}>Заведите пользователя с ролью «Автор»</StepHead>
                  <p className="small" style={{ margin: 0 }}>
                    В админке WordPress: «Пользователи», добавить нового, роль «Автор». Администратора и «Редактора» кабинет не примет: они могут вставлять на сайт любой код.
                  </p>
                </li>
                <li className="step" data-step="wp-allow">
                  <StepHead n={2}>Разрешите доступ</StepHead>
                  <p className="small" style={{ margin: 0 }}>
                    Откроется ваш сайт: войдите под «Автором» и подтвердите. Мы сохраним доступ в зашифрованном виде, отключить можно в любой момент.
                  </p>
                  <details>
                    <summary>WordPress стоит не в корне сайта?</summary>
                    <div className="field">
                      <label htmlFor="wp-path-auth">Подкаталог, например /blog</label>
                      <input id="wp-path-auth" className="input" value={path} onChange={(e) => setPath(e.target.value)} maxLength={100} autoComplete="off" spellCheck={false} placeholder="/blog" />
                    </div>
                  </details>
                  <div className="row">
                    <button className="btn primary" onClick={() => void authorize(path.trim())} disabled={busy}>
                      {busy ? "Открываем сайт…" : "Разрешить доступ на сайте"}
                    </button>
                    {!formOpen && (
                      <button className="btn ghost" onClick={() => { setFormOpen(true); setError(null); setReturned(null); }} disabled={busy}>
                        Не получилось? Подключить вручную
                      </button>
                    )}
                  </div>
                </li>
              </ol>
            </div>
          )}

          {showForm && (
            <form className="stack" onSubmit={(e) => void submit(e)} autoComplete="off" aria-label="Пароль приложения WordPress">
              <p className="small muted">
                Заведите отдельного пользователя с ролью «Автор», создайте в его профиле пароль приложения (раздел Application Passwords) и введите логин и пароль ниже. Основной пароль сюда не вводите. Пароль приложения создавайте сами, не через ИИ или помощника: его видит тот, кто создает.
              </p>
              <div className="field">
                <label htmlFor="wp-user">Логин WordPress</label>
                <input id="wp-user" className="input" value={username} onChange={(e) => setUsername(e.target.value)} maxLength={60} autoComplete="off" spellCheck={false} />
              </div>
              <div className="field">
                <label htmlFor="wp-pass">Пароль приложения</label>
                <input id="wp-pass" className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} maxLength={64} autoComplete="off" spellCheck={false} />
                <p className="hint">24 буквы и цифры группами по 4. Не отправляйте этот пароль в почту и мессенджеры, в том числе нам.</p>
              </div>
              {live && (
                <details>
                  <summary>WordPress в подкаталоге?</summary>
                  <div className="field">
                    <label htmlFor="wp-path">Подкаталог, например /blog</label>
                    <input id="wp-path" className="input" value={path} onChange={(e) => setPath(e.target.value)} maxLength={100} autoComplete="off" spellCheck={false} placeholder="/blog" />
                  </div>
                </details>
              )}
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
