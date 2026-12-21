import { useEffect, useRef, useState, type FormEvent } from "react";
import { useLocation } from "react-router-dom";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import type { TelegramAccess as Access } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { TELEGRAM_CONSENT_TEXT, TELEGRAM_CONSENT_VERSION, telegramError, telegramReason } from "../tgChannel";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";
import "./Settings.css";

/** Ключ проекта у родителя сбрасывает форму и игнорирует ответы старого проекта. */
export function TelegramAccess() {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const [data, setData] = useState<Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [token, setToken] = useState("");
  const [channel, setChannel] = useState("");
  const [consent, setConsent] = useState(false);
  const alive = useRef(false);
  const root = useRef<HTMLElement>(null);
  const { hash } = useLocation();

  // Ссылка из «Настроек» (/connect#telegram): оболочка после смены маршрута прокручивает страницу в начало, поэтому кадром позже.
  useEffect(() => {
    if (hash !== "#telegram" || loading) return;
    const frame = requestAnimationFrame(() => root.current?.scrollIntoView?.({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [hash, loading]);

  function clearForm() {
    setToken("");
    setChannel("");
    setConsent(false);
    setForm(false);
  }

  useEffect(() => {
    alive.current = true;
    api.getTelegramAccess().then(
      (r) => { if (alive.current) { setData(r); setLoading(false); } },
      (e: unknown) => { if (alive.current) { setError(telegramError(e)); setLoading(false); } },
    );
    return () => { alive.current = false; };
  }, [api]);

  async function reload() {
    setLoading(true);
    setError(null);
    try {
      const r = await api.getTelegramAccess();
      if (alive.current) setData(r);
    } catch (e) {
      if (alive.current) { setData(null); setError(telegramError(e)); }
    } finally {
      if (alive.current) setLoading(false);
    }
  }

  function sameProject() {
    if (activeProject() === me.client.id) return true;
    clearForm();
    setError("Проект изменился. Откройте настройки заново.");
    return false;
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!owner || busy || !token.trim() || !channel.trim() || !consent || !sameProject()) return;
    const input = { token: token.trim(), channel: channel.trim(), consent, consent_version: TELEGRAM_CONSENT_VERSION };
    setToken("");
    setConsent(false);
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await api.saveTelegramAccess(input);
      if (alive.current) { setData(r); clearForm(); setNotice("Канал подключен."); }
    } catch (err) {
      if (alive.current) setError(telegramError(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function check() {
    if (!owner || busy || !sameProject()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await api.checkTelegramAccess();
      if (alive.current) {
        setData(r);
        if (r.problem) setError(telegramReason(r.problem) ?? "Проверка временно недоступна.");
        else if (r.status === "active") setNotice("Доступ проверен.");
      }
    } catch (e) {
      if (alive.current) setError(telegramError(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function disconnect() {
    if (!owner || busy || !sameProject()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await api.disconnectTelegram();
      if (!r.disconnected) throw new Error();
      if (alive.current) {
        clearForm();
        setConfirm(false);
        setNotice("Подключение удалено у нас. Отзовите токен в @BotFather командой /revoke.");
        await reload();
      }
    } catch (e) {
      if (alive.current) setError(telegramError(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const live = data?.status === "active" || data?.status === "needs_action";
  const outdated = data !== null && data.consent_version !== TELEGRAM_CONSENT_VERSION;
  return (
    <section className="card stack tg-card" id="telegram" ref={root} aria-labelledby="tg-h">
      <div className="panel-title">
        <h2 id="tg-h">Telegram-канал</h2>
        {data && <Badge tone={data.status === "active" ? "ok" : data.status === "needs_action" ? "warn" : undefined}>
          {data.status === "active" ? "Подключено" : data.status === "needs_action" ? "Нужно действие" : "Не подключено"}
        </Badge>}
      </div>
      {loading && <LoadingBlock rows={1} label="Загружаем состояние Telegram" />}
      {error && <Banner kind="crit">{error}{" "}
        <button className="btn sm" disabled={busy || loading} onClick={() => void reload()}>Обновить состояние</button>
      </Banner>}
      {notice && <Banner kind="info">{notice}</Banner>}
      {!loading && !data && <button className="btn" onClick={() => void reload()}>Повторить</button>}
      {!loading && data && <>
        {!live && !form && <p className="small muted">Анонсы статей в вашем канале от имени вашего бота.</p>}
        {live && <dl className="settings-dl small">
          <div><dt className="muted">Канал</dt><dd style={{ margin: 0 }}>{data.channel_title ?? data.channel ?? "Нет данных"}{data.channel && data.channel_title && data.channel !== data.channel_title ? ` (${data.channel})` : ""}</dd></div>
          <div><dt className="muted">Бот</dt><dd style={{ margin: 0 }}>{data.bot ?? "Нет данных"} {data.token_mask ?? ""}</dd></div>
          <div><dt className="muted">Последняя проверка</dt><dd style={{ margin: 0 }}>{data.checked_at ? fmtDate(data.checked_at) : "Нет данных"}</dd></div>
        </dl>}
        {data.reason && <Banner kind={data.status === "needs_action" ? "warn" : "info"}>
          {telegramReason(data.reason) ?? "Состояние подключения изменилось. Проверьте доступ."}
        </Banner>}
        {data.status === "active" && !form && <p className="small muted">Канал готов. Автоматическая отправка анонсов пока не включена.</p>}
        {!owner && <p className="small muted">Подключением управляет только владелец клиента.</p>}
        {/* не синяя: на «Подключениях» единственная синяя кнопка у текущего шага (решение 101) */}
        {owner && !form && !confirm && <div className="row">
          {live && <button className="btn" disabled={busy} onClick={() => void check()}>Проверить доступ</button>}
          <button className="btn" disabled={busy} onClick={() => { setForm(true); setError(null); setNotice(null); }}>
            {live ? "Заменить подключение" : "Подключить Telegram"}
          </button>
          {live && <button className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Отключить</button>}
        </div>}
        {owner && confirm && <Banner kind="warn">
          Удалить сохраненный токен и остановить публикации в этот канал? Токен в Telegram нужно отозвать самостоятельно.
          <div className="row">
            <button className="btn danger" disabled={busy} onClick={() => void disconnect()}>Да, отключить</button>
            <button className="btn" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
          </div>
        </Banner>}
        {owner && form && <form className="stack" onSubmit={(e) => void submit(e)} autoComplete="off">
          <ol className="small tg-steps">
            <li>Создайте бота в <a href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer">@BotFather</a> и скопируйте токен.</li>
            <li>Добавьте бота в администраторы канала. Оставьте ему только право «Публикация сообщений».</li>
            <li>Вставьте токен и адрес канала ниже.</li>
          </ol>
          <div className="field">
            <label htmlFor="tg-token">Токен бота</label>
            <input id="tg-token" className="input" autoFocus type="password" autoComplete="new-password" maxLength={200} value={token} onChange={(e) => setToken(e.target.value)} required />
          </div>
          <div className="field">
            <label htmlFor="tg-channel">Канал</label>
            <input id="tg-channel" className="input" placeholder="@channel или https://t.me/channel" aria-describedby="tg-hint" maxLength={200} value={channel} onChange={(e) => setChannel(e.target.value)} required />
            <p id="tg-hint" className="hint">У закрытого канала нужен числовой ID вида -100… При проверке в канал ничего не отправляем. Отозвать токен можно в @BotFather командой /revoke: отключение в кабинете стирает его только у нас.</p>
          </div>
          <label className="check-row"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} /><span className="small">{TELEGRAM_CONSENT_TEXT}</span></label>
          {outdated && <Banner kind="warn">Версия кабинета устарела. Обновите страницу перед подключением.</Banner>}
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy || outdated || !token.trim() || !channel.trim() || !consent}>{busy ? "Проверяем…" : "Проверить и подключить"}</button>
            <button className="btn" type="button" disabled={busy} onClick={clearForm}>Отмена</button>
          </div>
        </form>}
      </>}
    </section>
  );
}
