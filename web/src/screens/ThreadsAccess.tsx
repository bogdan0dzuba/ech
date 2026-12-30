import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import type { ThreadsAccess as Access } from "../api/types";
import { useMe } from "../auth/session";
import { isConnectionChanged } from "../expectedSite";
import { isOwner } from "../roles";
import { THREADS_CONSENT_TEXT, THREADS_CONSENT_VERSION, threadsError, threadsHidden, threadsReason } from "../threadsChannel";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { useAsked } from "../ui/useAsked";
import { useHashAnchor } from "../ui/useHashAnchor";
import { type ChannelState, useChannelState } from "./channelState";

/** Профиль Threads клиента: подключается входом в Threads. Возврат оттуда: /connect?threads=ok или код отказа. */
export function ThreadsAccess({ onState }: { onState?: (s: ChannelState) => void } = {}) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const [params] = useSearchParams();
  const { hash } = useLocation();
  const navigate = useNavigate();
  const [back] = useState(params.get("threads"));
  const [data, setData] = useState<Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(back && back !== "ok" ? threadsError({ code: back }) : null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirm, setConfirm] = useAsked(data?.version);
  const alive = useRef(false);
  const root = useRef<HTMLElement>(null);
  useHashAnchor("#threads", root, !loading);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.getThreadsAccess();
      if (alive.current) setData(r);
      return r;
    } catch (e) {
      if (alive.current) { setData(null); setError(threadsError(e)); }
      return null;
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    alive.current = true;
    void load().then((r) => {
      // «подключен» говорим по ответу сервера, а не по адресу: ссылку с ?threads=ok может открыть кто угодно
      if (alive.current && back === "ok" && r?.status === "active") setNotice("Профиль подключен, посты о новых статьях включены.");
    });
    return () => { alive.current = false; };
  }, [load, back]);

  useEffect(() => {
    if (!params.has("threads")) return;
    const rest = new URLSearchParams(params);
    rest.delete("threads");
    navigate({ search: rest.toString(), hash }, { replace: true }); // якорь держит строку раскрытой
  }, [params, hash, navigate]);

  /** Одно изменение за раз и только в том проекте, который открыт. */
  async function act(run: () => Promise<void>, say?: (text: string) => void) {
    if (!owner || busy) return;
    if (activeProject() !== me.client.id) {
      setError("Проект изменился. Обновите страницу.");
      say?.("Проект изменился. Обновите страницу.");
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await run();
    } catch (e) {
      if (alive.current) { setError(threadsError(e)); say?.(threadsError(e)); }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const connect = () => act(async () => {
    const { url } = await api.startThreads(THREADS_CONSENT_VERSION);
    if (!alive.current) return;
    if (url) window.location.assign(url);
    else await load(); // демо: профиль подключен без входа
  });

  const check = () => act(async () => {
    const r = await api.checkThreadsAccess().catch((e) => {
      if (threadsError(e) !== threadsReason("rate_limited")) throw e;
      return null; // нажали дважды: это не сбой
    });
    if (!alive.current) return;
    if (!r) return setNotice("Только что проверяли. Повторите через 10 секунд.");
    setData(r);
    if (r.problem) setError(threadsReason(r.problem) ?? threadsError(null));
    else if (r.status === "active") setNotice("Все в порядке.");
  });

  /** say: нажали выключатель свернутой строки, итог внутри карточки не виден. */
  const autopost = (enabled: boolean, say?: (text: string) => void) => act(async () => {
    const r = await api.setThreadsAutopost(enabled);
    if (!alive.current) return;
    setData(r);
    const done = r.autopost ? "Посты включены: придут для статей, которые выйдут с этого момента." : "Посты выключены. Вышедшие остаются в профиле.";
    setNotice(done);
    say?.(done);
  }, say);

  const disconnect = () => act(async () => {
    const r = await api.disconnectThreads(data?.version).catch(async (e) => {
      if (isConnectionChanged(e) && alive.current) {
        setConfirm(false);
        const now = await api.getThreadsAccess().catch(() => null); // показать, что подключено сейчас; ошибку покажет act
        if (now && alive.current) setData(now);
      }
      throw e;
    });
    if (!r.disconnected) throw new Error();
    if (!alive.current) return;
    setConfirm(false);
    await load();
    if (alive.current) setNotice("Профиль отключен, доступ у нас стерт. Уберите Echo AI и в настройках Threads, в разрешениях для сайтов.");
  });

  const gone = (!data && loading) || (threadsHidden(data) && !error && !notice);
  useChannelState(onState, data?.status ?? null, loading, gone, data?.profile ? `@${data.profile}` : null,
    { reason: data?.reason, muted: data?.autopost === false, busy, set: owner ? (on) => void autopost(on, toast) : undefined, url: data?.profile_url });
  const live = data?.status === "active" || data?.status === "needs_action";
  const outdated = data !== null && data.consent_version !== THREADS_CONSENT_VERSION;
  const canStart = data !== null && data.available && data.ready;
  if (gone) return null; // до ответа сервера карточка не мелькает
  return (
    <section className="card stack tg-card" id="threads" ref={root} aria-labelledby="threads-h">
      <div className="panel-title">
        <h2 id="threads-h">Профиль Threads</h2>
        {data && <Badge tone={data.status === "active" ? "ok" : data.status === "needs_action" ? "warn" : undefined}>
          {data.status === "active" ? "Подключено" : data.status === "needs_action" ? "Нужно действие" : "Не подключено"}
        </Badge>}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {notice && <Banner kind="info">{notice}</Banner>}
      {!loading && !data && <div className="row"><button className="btn" onClick={() => { setError(null); void load(); }}>Повторить</button></div>}
      {data && <>
        {live && <p className="tg-now">
          <b>{data.profile_url ? <a href={data.profile_url} target="_blank" rel="noopener noreferrer">@{data.profile}</a> : `@${data.profile ?? ""}`}</b>
          {data.checked_at && <span className="muted small"> проверено {fmtDate(data.checked_at)}</span>}
        </p>}
        {data.reason && data.reason !== "client" && <Banner kind={data.status === "needs_action" ? "warn" : "info"}>
          {threadsReason(data.reason) ?? "Проверьте подключение профиля."}
          {live && !canStart && " Сейчас подключает команда Echo AI: напишите нам."}
        </Banner>}
        {live && (owner
          ? <label className="check-row tg-auto">
            <input type="checkbox" checked={data.autopost} disabled={busy} onChange={(e) => void autopost(e.target.checked)} />
            <span>Публиковать посты о новых статьях автоматически</span>
          </label>
          : <p className="small muted">{data.autopost ? "Посты о новых статьях публикуются автоматически." : "Автоматические посты выключены."}</p>)}
        {!live && <p className="small muted">Сюда Echo AI будет публиковать короткие посты о новых статьях со ссылкой на сайт. Нажмите кнопку, войдите в нужный профиль Threads и разрешите доступ. Профиль должен быть открытым.</p>}
        {!owner && <p className="small muted">Профилем управляет владелец проекта.</p>}
        {owner && canStart && !confirm && data.status !== "active" && <p className="small muted">{THREADS_CONSENT_TEXT}</p>}
        {owner && outdated && <Banner kind="warn">{threadsReason("consent_outdated")}</Banner>}
        {owner && !confirm && <div className="row">
          {data.status !== "active" && canStart && <button className="btn" disabled={busy || outdated} onClick={() => void connect()}>
            {live ? "Подключить заново" : "Разрешить и подключить"}
          </button>}
          {live && <button className="btn" disabled={busy} onClick={() => void check()}>Проверить</button>}
          {live && <button className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Отключить</button>}
        </div>}
        {owner && confirm && <Banner kind="warn">
          Отключить профиль? Посты о статьях в нем больше не появятся.
          <div className="row">
            <button className="btn danger" disabled={busy} onClick={() => void disconnect()}>Да, отключить</button>
            <button className="btn" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
          </div>
        </Banner>}
      </>}
    </section>
  );
}
