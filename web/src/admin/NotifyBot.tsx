import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import type { NotifyBot as Bot } from "../api/types";
import { Badge, Banner, ErrorState, LoadingBlock, PageHead, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { AdminOnlyNotice, SectionClosedNotice } from "./AdminOnly";
import { fmtDateTime } from "./aiKeysModel";
import { botLink, botState, isAdminOnly, isReauth, isSectionClosed, notifyBotErrorText, REAUTH_TEXT, validateToken } from "./notifyBotModel";
import BankIncome from "./BankIncome";
import TeamAlert from "./TeamAlert";
import { TotpReauth } from "./Totp";

type Load = { status: "loading" } | { status: "error"; error: unknown } | { status: "ready" };

/**
 * Админка: токен общего бота, анонсы в каналы и сводки (docs/TELEGRAM.md, docs/TELEGRAM-NOTIFY.md). Видит раздел «Ключи ИИ» (решение 52), менять токен может
 * только суперадмин. Токен живет только в поле формы, пока его вводят: после сохранения форма
 * пересоздается, обратно сервер его не отдает (имя бота и последние 4 знака).
 */
export default function NotifyBot({ canEdit = true }: { canEdit?: boolean }) {
  const api = useApi();
  const [load, setLoad] = useState<Load>({ status: "loading" });
  const [bot, setBot] = useState<Bot | null>(null);
  // До какого времени доступны изменения, берем у списка ключей ИИ: у ответа бота своего поля нет.
  const [reauth, setReauth] = useState(false);
  const [checking, setChecking] = useState(false);
  const [editing, setEditing] = useState(false);
  const [nonce, setNonce] = useState(0);
  const [token, setToken] = useState("");
  const [tokenError, setTokenError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const alive = useAlive();

  const fetchAll = useCallback(async () => {
    const b = await api.getNotifyBot();
    if (!alive.current) return;
    setBot(b);
    if (canEdit) {
      try {
        const k = await api.listAiKeys();
        if (alive.current) setReauth(k.fresh_until === null || !(Date.parse(k.fresh_until) > Date.now()));
      } catch {
        /* нет данных о свежести входа: покажем ошибку, если сервер откажет при сохранении */
      }
    }
  }, [api, canEdit]);

  const reload = useCallback(() => {
    setLoad({ status: "loading" });
    fetchAll().then(
      () => alive.current && setLoad({ status: "ready" }),
      (error) => alive.current && setLoad({ status: "error", error }),
    );
  }, [fetchAll]);
  useEffect(reload, [reload]);

  const failure = (e: unknown): string | null => {
    if (isReauth(e)) {
      setReauth(true);
      return null;
    }
    return notifyBotErrorText(e);
  };

  async function check() {
    if (checking) return;
    setChecking(true);
    setNotice(null);
    try {
      const b = await api.getNotifyBot();
      if (!alive.current) return;
      setBot(b);
      toast(`Бот: ${botState(b).label.toLowerCase()}`);
    } catch (e) {
      if (alive.current) setNotice(notifyBotErrorText(e));
    } finally {
      if (alive.current) setChecking(false);
    }
  }

  async function save(ev: FormEvent) {
    ev.preventDefault();
    const bad = validateToken(token);
    setTokenError(bad);
    if (bad) return;
    setSaving(true);
    setFormError(null);
    setNotice(null);
    try {
      const b = await api.setNotifyBotToken(token.trim());
      if (!alive.current) return;
      // Токен из состояния React убираем сразу: поле пересоздается пустым.
      setToken("");
      setBot(b);
      setReauth(false);
      setEditing(false);
      setNonce((n) => n + 1);
      toast(`Бот ${b.bot ?? ""}: ${botState(b).label.toLowerCase()}`.trim());
    } catch (e) {
      if (!alive.current) return;
      // Причину показываем под кнопкой «Сохранить»: плашка входа наверху страницы легко остается незамеченной.
      setFormError(failure(e) ?? `${REAUTH_TEXT} Введите код из приложения в плашке вверху страницы, затем сохраните токен снова.`);
    } finally {
      if (alive.current) setSaving(false);
    }
  }

  async function remove() {
    setRemoving(true);
    try {
      await api.removeNotifyBot();
      if (!alive.current) return;
      setBot({ configured: false, bot: null, key_hint: "", status: "unchecked", check_error: null, updated_at: null, webhook: null });
      setConfirmRemove(false);
      setReauth(false);
      toast("Бот удален: анонсы и сводки остановлены");
    } catch (e) {
      if (!alive.current) return;
      setConfirmRemove(false);
      const text = failure(e);
      if (text) setNotice(text);
    } finally {
      if (alive.current) setRemoving(false);
    }
  }

  const openEdit = () => {
    setEditing(true);
    setToken("");
    setTokenError(null);
    setFormError(null);
    setConfirmRemove(false);
    setNonce((n) => n + 1);
  };
  const closeEdit = () => {
    setEditing(false);
    setToken("");
    setTokenError(null);
    setFormError(null);
    setNonce((n) => n + 1);
  };

  const head = (
    <PageHead title="Telegram-бот" sub="Публикует анонсы статей в каналы клиентов и присылает сводки. Админам с разделом «Клиенты» делает диагностику сайтов: каждый подключает ее себе в «Аудите для продаж»." />
  );

  if (load.status === "loading")
    return (
      <div className="stack-lg">
        {head}
        <LoadingBlock rows={3} label="Загружаем бота" />
      </div>
    );
  if (load.status === "error") {
    if (isAdminOnly(load.error)) return <AdminOnlyNotice />;
    if (isSectionClosed(load.error)) return <SectionClosedNotice />;
    return (
      <div className="stack-lg">
        {head}
        <ErrorState title="Не удалось загрузить бота" hint={notifyBotErrorText(load.error)} onRetry={reload} />
      </div>
    );
  }

  const b = bot as Bot;
  const st = botState(b);
  const link = botLink(b.bot);
  const w = b.webhook;
  const showForm = canEdit && (editing || !b.configured);
  return (
    <div className="stack-lg">
      {head}
      {!canEdit && <Banner kind="info">Менять токен бота может только суперадмин. Вы видите состояние и можете нажать «Проверить».</Banner>}
      {canEdit && reauth && <TotpReauth text={REAUTH_TEXT} onDone={() => setReauth(false)} />}
      {notice && <Banner kind="crit">{notice}</Banner>}

      <article className="card stack" aria-labelledby="nb-h">
        <div className="panel-title" style={{ marginBottom: 0 }}>
          <h2 id="nb-h">
            {!b.configured ? "Бот не настроен" : link ? (
              <a href={link} target="_blank" rel="noreferrer noopener">
                {b.bot}
              </a>
            ) : (
              (b.bot ?? "Бот")
            )}
          </h2>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
        {st.tone !== "ok" && <p className="small muted">{st.hint}</p>}
        {b.configured && confirmRemove ? (
          <Banner kind="warn">
            <b>Удалить бота?</b> Токен будет стерт на сервере, webhook отключен, сводки клиентам и публикации в их каналы остановятся. Вернуть токен нельзя: понадобится вставить его заново.
            <span className="row" style={{ marginTop: 10 }}>
              <button className="btn danger sm" onClick={() => void remove()} disabled={removing}>
                {removing ? "Удаляем…" : "Да, удалить"}
              </button>
              <button className="btn ghost sm" onClick={() => setConfirmRemove(false)} disabled={removing}>
                Не удалять
              </button>
            </span>
          </Banner>
        ) : (
          b.configured &&
          !editing && (
            <details key={st.label} open={st.tone !== "ok"}>
              <summary className="small">Подробности и настройка</summary>
              <div className="stack" style={{ marginTop: 10 }}>
                <dl className="kv small">
                  {b.key_hint && (
                    <>
                      <dt>Токен</dt>
                      <dd className="mono">{b.key_hint}</dd>
                    </>
                  )}
                  <dt>Webhook</dt>
                  <dd>{w?.url_ours === true ? "подключен" : w?.url_ours === false ? "указан чужой адрес" : "нет данных"}</dd>
                  <dt>Ждут доставки</dt>
                  <dd>{w?.pending_update_count == null ? "нет данных" : w.pending_update_count}</dd>
                  {w?.last_error_at && (
                    <>
                      <dt>Ошибка Telegram</dt>
                      <dd>
                        {fmtDateTime(w.last_error_at)}: {w.last_error_message ?? "текст не передан"}
                      </dd>
                    </>
                  )}
                  <dt>Изменен</dt>
                  <dd>{fmtDateTime(b.updated_at)}</dd>
                </dl>
                <div className="row">
                  <button className="btn sm" onClick={() => void check()} disabled={checking}>
                    {checking ? "Проверяем…" : "Проверить"}
                  </button>
                  {canEdit && (
                    <button className="btn sm" onClick={openEdit}>
                      Заменить токен
                    </button>
                  )}
                  {canEdit && (
                    <button className="btn sm danger" onClick={() => setConfirmRemove(true)}>
                      Удалить бота
                    </button>
                  )}
                </div>
              </div>
            </details>
          )
        )}
      </article>

      {showForm && (
        <section className="card stack" aria-labelledby="nb-form-h">
          <div className="panel-title" style={{ marginBottom: 0 }}>
            <h2 id="nb-form-h">{b.configured ? "Заменить токен" : "Добавить бота"}</h2>
          </div>
          <form key={nonce} className="stack" onSubmit={(e) => void save(e)} noValidate aria-label={b.configured ? "Форма замены" : "Форма добавления"}>
            <div className="field">
              <label htmlFor="nb-token">Токен бота</label>
              <input
                id="nb-token"
                type="password"
                className={`input ${tokenError ? "invalid" : ""}`}
                value={token}
                onChange={(e) => {
                  setToken(e.target.value);
                  setTokenError(null);
                }}
                autoComplete="new-password" /* off Chrome игнорирует и предлагает сохранить токен в менеджер паролей */
                spellCheck={false}
                data-lpignore="true"
                data-1p-ignore="true"
                aria-describedby="nb-token-h"
                aria-invalid={tokenError ? true : undefined}
              />
              <span id="nb-token-h" className="hint">
                Получить токен: @BotFather, команда /newbot. Токен никому не пересылайте: вставьте только сюда. На сервере он хранится зашифрованным, после сохранения видны только последние 4 знака.
              </span>
              {tokenError && <span className="error-text">{tokenError}</span>}
            </div>
            {b.configured && <Banner kind="warn">Токен другого бота сломает все привязки клиентов: чаты и каналы придется подключать заново. Токен того же бота после /revoke ничего не ломает.</Banner>}
            {formError && <Banner kind="crit">{formError}</Banner>}
            <div className="row">
              <button type="submit" className="btn admin" disabled={saving}>
                {saving ? "Сохраняем…" : "Сохранить"}
              </button>
              {b.configured && (
                <button type="button" className="btn ghost" onClick={closeEdit} disabled={saving}>
                  Отмена
                </button>
              )}
            </div>
          </form>
        </section>
      )}
      {b.configured && <TeamAlert canEdit={canEdit} onReauth={() => setReauth(true)} />}
      {canEdit && <BankIncome botReady={b.configured} onReauth={() => setReauth(true)} />}
      {!canEdit && !b.configured && <Banner kind="info">Токен вводит суперадмин. Пока бот не настроен, клиенты не смогут привязать чат.</Banner>}
    </div>
  );
}
