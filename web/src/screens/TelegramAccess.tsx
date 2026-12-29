import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import { ApiRequestError, type TelegramAccess as Access } from "../api/types";
import { useMe } from "../auth/session";
import { isConnectionChanged } from "../expectedSite";
import { isOwner } from "../roles";
import { TELEGRAM_CHANGED, TELEGRAM_CONSENT_TEXT, TELEGRAM_CONSENT_VERSION, telegramError, telegramReason } from "../tgChannel";
import { Badge, Banner, fmtDate, LoadingBlock, toast } from "../ui/kit";
import { CopyButton } from "./ProviderGuide";
import { useAsked } from "../ui/useAsked";
import { type ChannelState, useChannelState } from "./channelState";
import { useHashAnchor } from "../ui/useHashAnchor";
import { hostOf } from "../wizard";

/** Как часто спрашивать сервер, появился ли в канале пост с кодом. */
export const POLL_MS = 4000;

const channelName = (c: { channel: string | null; channel_title: string | null }) =>
  c.channel_title ? `${c.channel_title}${c.channel ? ` (@${c.channel})` : ""}` : c.channel ? `@${c.channel}` : "без названия";

/** Адрес открытого канала. У закрытого публичного имени нет, ссылки тоже. */
const channelUrl = (name: string | null | undefined) => (name ? `https://t.me/${name}` : null);

/** Адрес как есть, вместе с www: разрешение на анонсы привязано к точному адресу. */
const siteHost = (url: string) => url.replace(/^https?:\/\//, "").replace(/\/$/, "");

/** Telegram-канал клиента: общий бот Echo AI и код в канале. Ключ проекта у родителя сбрасывает код и поздние ответы. */
export function TelegramAccess({ onState }: { onState?: (s: ChannelState) => void } = {}) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const [data, setData] = useState<Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [connected, setConnected] = useState(false); // только что подключили: напомнить убрать пост с кодом
  const [code, setCode] = useState<string | null>(null); // сервер показывает код один раз, после перезагрузки нужен новый
  const [hidden, setHidden] = useState(false); // «Отмена»: шаги свернуты, выданный код догорит сам
  const [confirm, setConfirm] = useAsked(data?.version);
  const alive = useRef(false);
  const root = useRef<HTMLElement>(null);
  useHashAnchor("#telegram", root, !loading);

  // Порядок ответов (№1206): чтение, начатое до действия или до более нового чтения, их итог не заменяет.
  const order = useRef({ next: 0, shown: 0, acting: false });
  const show = useCallback((r: Access) => {
    order.current.shown = ++order.current.next;
    setData(r);
  }, []);
  /** Прочитать состояние и показать его; null: на экране уже более новое. */
  const read = useCallback(async (): Promise<Access | null> => {
    const o = order.current;
    for (;;) {
      const mine = ++o.next;
      const during = o.acting;
      const r = await api.getTelegramAccess();
      if (mine > o.shown) {
        o.shown = mine;
        if (alive.current) setData(r);
        return r;
      }
      // начато во время действия: могло увидеть и состояние новее его итога, поэтому читаем еще раз
      if (!during || !alive.current) return null;
    }
  }, [api]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    const before = order.current.shown;
    try {
      await read();
    } catch (e) {
      // другое чтение уже показало состояние новее: сбой этого его не стирает
      if (alive.current && order.current.shown === before) { setData(null); setError(telegramError(e)); }
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [read]);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; };
  }, [load]);

  useEffect(() => {
    // без индикатора загрузки: экран открыт, сбой не показываем
    const reread = () => void read().catch(() => undefined);
    window.addEventListener(TELEGRAM_CHANGED, reread);
    return () => window.removeEventListener(TELEGRAM_CHANGED, reread);
  }, [read]);

  // сменили адрес сайта: анонсы нового выключены, прежний переключатель о другом сайте
  const siteUrl = me.site?.url;
  const readFor = useRef(siteUrl);
  useEffect(() => {
    if (readFor.current === siteUrl) return;
    readFor.current = siteUrl;
    void read().catch(() => undefined);
  }, [read, siteUrl]);

  const waiting = owner && !hidden && data?.pending?.state === "waiting";
  useEffect(() => {
    if (!waiting) return;
    const before = data;
    let stop = false;
    let timer = 0;
    const tick = async () => {
      if (!document.hidden) {
        // сбой опроса не показываем: следующая попытка через несколько секунд
        const r = await read().catch(() => null);
        if (stop) return;
        if (r && r.pending?.state !== "waiting") {
          setCode(null);
          // ожидания больше нет: код догорел или канал подключили в другой вкладке, тогда состояние уже другое
          if (!r.pending && r.status === before?.status && r.checked_at === before.checked_at) setError(telegramReason("code_expired"));
          return;
        }
      }
      timer = window.setTimeout(() => void tick(), POLL_MS);
    };
    timer = window.setTimeout(() => void tick(), POLL_MS);
    return () => { stop = true; window.clearTimeout(timer); };
  }, [read, waiting]);

  /** Одно изменение за раз и только в том проекте, который открыт. */
  async function act(run: () => Promise<void>, say?: (text: string) => void) {
    if (!owner || busy) return;
    if (activeProject() !== me.client.id) {
      setError("Проект изменился. Обновите страницу.");
      say?.("Проект изменился. Обновите страницу.");
      return;
    }
    setBusy(true);
    order.current.acting = true;
    setError(null);
    setNotice(null);
    setConnected(false);
    try {
      await run();
    } catch (e) {
      if (alive.current) { setError(telegramError(e)); say?.(telegramError(e)); }
    } finally {
      order.current.acting = false;
      if (alive.current) setBusy(false);
    }
  }

  const start = () => act(async () => {
    const { code: fresh, ...r } = await api.issueTelegramCode();
    if (alive.current) { show(r); setCode(fresh); setHidden(false); setConfirm(false); }
  });

  const accept = (found_at: string) => act(async () => {
    const r = await api.confirmTelegram({ found_at, consent: true, consent_version: TELEGRAM_CONSENT_VERSION });
    if (alive.current) { show(r); setNotice("Канал подключен, анонсы новых статей включены."); setConnected(true); }
  });

  const check = () => act(async () => {
    const r = await api.checkTelegramAccess();
    if (!alive.current) return;
    show(r);
    if (r.problem) setError(telegramReason(r.problem) ?? telegramError(null));
    else if (r.status === "active") setNotice("Все в порядке.");
  });

  /** say: нажали выключатель свернутой строки, итог внутри карточки не виден. */
  const autopost = (enabled: boolean, say?: (text: string) => void) => act(async () => {
    let r: Access;
    try {
      r = await api.setTelegramAutopost(enabled, data?.autopost_version ?? null);
    } catch (e) {
      // решение относилось к прежнему сайту или каналу: сначала показываем нынешние
      if (e instanceof ApiRequestError && e.code === "autopost_changed") await read().catch(() => undefined);
      throw e;
    }
    if (!alive.current) return;
    show(r);
    const done = r.autopost ? "Анонсы включены: придут для статей, которые выйдут с этого момента." : "Анонсы выключены. Вышедшие посты остаются в канале.";
    setNotice(done);
    say?.(done);
  }, say);

  const disconnect = () => act(async () => {
    const r = await api.disconnectTelegram(data?.version).catch(async (e) => {
      if (isConnectionChanged(e) && alive.current) {
        setConfirm(false);
        await read().catch(() => null); // показать, что подключено сейчас; ошибку покажет act
      }
      throw e;
    });
    if (!r.disconnected) throw new Error();
    if (!alive.current) return;
    setCode(null);
    setConfirm(false);
    await load();
    if (alive.current) setNotice("Канал отключен. Уберите бота из администраторов канала.");
  });

  const live = data?.status === "active" || data?.status === "needs_action";
  const pending = owner && !hidden ? data?.pending ?? null : null;
  useChannelState(onState, data?.status ?? null, loading, false, data && data.status !== "none" ? channelName(data) : null,
    { reason: data?.reason, muted: data?.autopost === false, busy, set: owner ? (on) => void autopost(on, toast) : undefined, asks: pending?.state === "found" ? "Нашли канал, ответьте, ваш ли он" : null, url: channelUrl(data?.channel) });
  // право вернули: хватит проверки; бота убирали: канал подключают заново (сервер вернет reconnect_needed)
  const checkable = data?.status === "active" || data?.reason === "no_post_right";
  const outdated = data !== null && data.consent_version !== TELEGRAM_CONSENT_VERSION;
  return (
    <section className="card stack tg-card" id="telegram" ref={root} aria-labelledby="tg-h">
      <div className="panel-title">
        <h2 id="tg-h">Telegram-канал</h2>
        {data && <Badge tone={data.status === "active" ? "ok" : data.status === "needs_action" ? "warn" : undefined}>
          {data.status === "active" ? "Подключен" : data.status === "needs_action" ? "Нужно действие" : "Не подключен"}
        </Badge>}
      </div>
      {loading && <LoadingBlock rows={1} label="Загружаем Telegram-канал" />}
      {error && <Banner kind="crit">{error}</Banner>}
      {notice && <Banner kind="info">{notice}</Banner>}
      {connected && data?.status === "active" && <Banner kind="warn"><b>Пост с кодом можно удалить.</b> Нажимать «Проверить» не нужно.</Banner>}
      {!loading && !data && <div className="row"><button className="btn" onClick={() => void load()}>Повторить</button></div>}
      {!loading && data && <>
        {live && <p className="tg-now"><b>{channelUrl(data.channel) ? <a href={channelUrl(data.channel)!} target="_blank" rel="noopener noreferrer">{channelName(data)}</a> : channelName(data)}</b>{data.checked_at && <span className="muted small"> проверен {fmtDate(data.checked_at)}</span>}</p>}
        {data.reason && data.reason !== "client" && <Banner kind={data.status === "needs_action" ? "warn" : "info"}>
          {telegramReason(data.reason) ?? "Проверьте подключение канала."}
        </Banner>}
        {live && !pending && (owner
          ? <label className="check-row tg-auto">
            <input type="checkbox" checked={data.autopost} disabled={busy} onChange={(e) => void autopost(e.target.checked)} />
            <span>Публиковать анонсы новых статей {data.site && <>сайта <b>{siteHost(data.site)}</b> </>}автоматически</span>
          </label>
          : <p className="small muted">{data.autopost ? "Анонсы новых статей публикуются автоматически." : "Автоматические анонсы выключены."}</p>)}
        {data.status === "none" && !pending && <p className="small muted">
          {data.bot ? "Сюда бот Echo AI будет публиковать анонсы статей." : "Подключение пока недоступно: бот Echo AI не настроен."}
        </p>}
        {!owner && <p className="small muted">Каналом управляет владелец проекта.</p>}

        {pending?.state === "waiting" && <div className="stack">
          <ol className="tg-steps">
            <li>
              Добавьте бота @{data.bot} в администраторы канала с правом «Публикация сообщений».
              {data.add_url && <div className="row"><a className="btn sm" href={data.add_url} target="_blank" rel="noopener noreferrer">Добавить в Telegram</a></div>}
            </li>
            <li>
              Опубликуйте код отдельным сообщением в своем канале. <b>Подписчики увидят этот одноразовый код.</b>
              {code
                ? <div className="row tg-code"><code>{code}</code><CopyButton value={code} what="код" /></div>
                : <div className="row"><button className="btn sm" disabled={busy} onClick={() => void start()}>Показать новый код</button></div>}
            </li>
          </ol>
          <Banner kind="warn">Порядок: опубликуйте отдельным постом → вернитесь в кабинет → подтвердите найденный канал → дождитесь сообщения «Канал подключен» → <b>удалите пост</b>. Нажимать «Проверить» не нужно.</Banner>
          <p className="small muted" role="status">Ждем код из канала. Он действует 30 минут.</p>
          <div className="row"><button className="btn" onClick={() => { setHidden(true); setCode(null); }}>Отмена</button></div>
        </div>}

        {pending?.state === "found" && <div className="stack" role="status">
          <p className="tg-now">Нашли канал <b>{channelName(pending)}</b>. Это ваш?</p>
          {pending.site && <p className="small">Анонсы будут о статьях сайта <b>{hostOf(pending.site)}</b>.</p>}
          <p className="small muted">{TELEGRAM_CONSENT_TEXT}</p>
          {outdated && <Banner kind="warn">{telegramReason("consent_outdated")}</Banner>}
          {/* не синяя: на «Подключениях» единственная синяя кнопка у текущего шага (решение 101) */}
          <div className="row">
            <button className="btn" disabled={busy || outdated} onClick={() => void accept(pending.found_at)}>{busy ? "Проверяем…" : "Да, разрешить и подключить"}</button>
            <button className="btn ghost" disabled={busy} onClick={() => void start()}>Нет, другой канал</button>
          </div>
        </div>}

        {owner && !pending && !confirm && <div className="row">
          {live && checkable && <button className="btn" disabled={busy} onClick={() => void check()}>Проверить</button>}
          {data.bot && <button className="btn" disabled={busy} onClick={() => void start()}>
            {!live ? "Подключить Telegram" : data.status === "active" ? "Сменить канал" : "Подключить заново"}
          </button>}
          {live && <button className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Отключить</button>}
        </div>}
        {owner && confirm && <Banner kind="warn">
          Отключить канал? Анонсы в нем больше не появятся.
          <div className="row">
            <button className="btn danger" disabled={busy} onClick={() => void disconnect()}>Да, отключить</button>
            <button className="btn" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
          </div>
        </Banner>}
      </>}
    </section>
  );
}
