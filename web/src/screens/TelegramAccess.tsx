import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useCompanyOn } from "./companyProfile/useCompanyOn";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import type { TelegramAccess as Access } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { TELEGRAM_CONSENT_TEXT, TELEGRAM_CONSENT_VERSION, telegramError, telegramReason } from "../tgChannel";
import { Badge, Banner, fmtDate, LoadingBlock } from "../ui/kit";

/** Ключ проекта у родителя сбрасывает форму и игнорирует ответы старого проекта. */
export function TelegramAccess() {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const company = useCompanyOn();
  const [data, setData] = useState<Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [autopostConfirm, setAutopostConfirm] = useState<string | null>(null);
  const [token, setToken] = useState("");
  const [channel, setChannel] = useState("");
  const [consent, setConsent] = useState(false);
  const alive = useRef(false);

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
    setAutopostConfirm(null);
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
      if (alive.current) { setData(r); setAutopostConfirm(null); clearForm(); setNotice("Канал подключен."); }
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

  async function setAutopost(enabled: boolean) {
    if (!owner || busy || !sameProject() || (data?.status !== "active" && (enabled || data?.status !== "needs_action")) || !data.connection_version ||
        typeof data.autopost_enabled !== "boolean" || (enabled && autopostConfirm !== data.connection_version)) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await api.setTelegramAutopost({ enabled, connection_version: data.connection_version });
      if (alive.current) {
        setData(r);
        setAutopostConfirm(null);
        setNotice("Настройки публикации сохранены.");
      }
    } catch (e) {
      if (alive.current) { setAutopostConfirm(null); setError(telegramError(e)); }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const live = data?.status === "active" || data?.status === "needs_action";
  const outdated = data !== null && data.consent_version !== TELEGRAM_CONSENT_VERSION;
  return (
    <section className="card stack" aria-labelledby="tg-h">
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
        {live && <dl className="stack small" style={{ margin: 0 }}>
          <div><dt className="muted">Канал</dt><dd style={{ margin: 0 }}>{data.channel_title ?? data.channel ?? "Нет данных"}{data.channel && data.channel_title && data.channel !== data.channel_title ? ` (${data.channel})` : ""}</dd></div>
          <div><dt className="muted">Бот</dt><dd style={{ margin: 0 }}>{data.bot ?? "Нет данных"} {data.token_mask ?? ""}</dd></div>
          <div><dt className="muted">Последняя проверка</dt><dd style={{ margin: 0 }}>{data.checked_at ? fmtDate(data.checked_at) : "Нет данных"}</dd></div>
        </dl>}
        {data.reason && <Banner kind={data.status === "needs_action" ? "warn" : "info"}>
          {telegramReason(data.reason) ?? "Состояние подключения изменилось. Проверьте доступ."}
        </Banner>}
        {live && data.connection_version && typeof data.autopost_enabled === "boolean" && (
          <div className="stack">
            <p className="small">
              {data.status === "needs_action" ? "Чтобы возобновить автопубликацию, восстановите доступ."
                : data.autopost_enabled ? "Автопубликация включена. Анонсы новых статей выйдут в этом канале после публикации на сайте."
                  : "Автопубликация выключена. При включении в канал будут поступать только анонсы новых статей."}
            </p>
            <p className="small muted">
              Для подготовки анонсов выберите Telegram в разделе «Каналы публикации».{" "}
              {company.on !== null && <Link to={company.on ? "/connect" : "/brief"}>
                {company.on ? "Открыть подключения" : "Открыть бриф"}
              </Link>}
            </p>
            {owner && data.status === "needs_action" && <button className="btn" disabled={busy} onClick={() => void setAutopost(false)}>Выключить автопубликацию</button>}
            {owner && data.status === "active" && !autopostConfirm && <div>
              <button className="btn" disabled={busy} onClick={() => data.autopost_enabled ? void setAutopost(false) : setAutopostConfirm(data.connection_version ?? null)}>
                {data.autopost_enabled ? "Выключить автопубликацию" : "Включить автопубликацию"}
              </button>
            </div>}
            {owner && autopostConfirm === data.connection_version && !data.autopost_enabled && <Banner kind="warn">
              Включить автоматическую отправку анонсов в канал «{data.channel_title ?? data.channel ?? "Telegram"}»? Только для новых статей, после их выхода на сайте.
              <div className="row">
                <button className="btn primary" disabled={busy} onClick={() => void setAutopost(true)}>Да, включить</button>
                <button className="btn" disabled={busy} onClick={() => setAutopostConfirm(null)}>Отмена</button>
              </div>
            </Banner>}
          </div>
        )}
        {!owner && <p className="small muted">Подключением управляет только владелец клиента.</p>}
        {owner && !form && !confirm && <div className="row">
          {live && <button className="btn" disabled={busy} onClick={() => void check()}>Проверить доступ</button>}
          <button className="btn primary" disabled={busy} onClick={() => { setForm(true); setError(null); setNotice(null); }}>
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
          <ol className="small">
            <li>Создайте бота в @BotFather и получите токен.</li>
            <li>Добавьте бота в администраторы вашего канала. Выдайте только право «Публикация сообщений», остальные права отключите.</li>
            <li>Введите токен и адрес канала. Для закрытого канала нужен числовой ID. Тестовое сообщение не отправляется.</li>
          </ol>
          <p className="small muted">Для отзыва токена в Telegram используйте @BotFather и команду /revoke. Отключение в кабинете удаляет токен только у нас.</p>
          <label htmlFor="tg-token">Токен бота</label>
          <input id="tg-token" type="password" autoComplete="new-password" maxLength={200} value={token} onChange={(e) => setToken(e.target.value)} required />
          <label htmlFor="tg-channel">Канал</label>
          <input id="tg-channel" placeholder="@channel или -100…" maxLength={200} value={channel} onChange={(e) => setChannel(e.target.value)} required />
          <label className="row"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> {TELEGRAM_CONSENT_TEXT}</label>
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
