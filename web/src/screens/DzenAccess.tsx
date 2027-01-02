import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import type { DzenAccess as Access, DzenCheck } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { Banner } from "../ui/kit";
import { DzenFeed } from "./DzenFeed";
import { DzenKit } from "./DzenKit";
import { type ChannelState, DZEN_ASKS, useChannelState } from "./channelState";
import { useHashAnchor } from "../ui/useHashAnchor";

const ERRORS: Record<string, string> = {
  bad_tag: "Это не похоже на метатег Дзена. Скопируйте в Студии строку целиком: она начинается с <meta name=\"zen-verification\".",
  no_channel: "Сначала сохраните адрес канала.",
  no_site: "Сначала укажите сайт проекта.",
  site_changed: "Сайт проекта сменился. Обновите страницу: шаги для нового сайта начнутся заново.",
  no_access: "Доступ к репозиторию сайта не работает. Проверьте его в строке «Сайт».",
  consent_outdated: "Текст разрешения обновился. Обновите страницу и прочитайте его заново.",
  no_tag: "Сначала вставьте строку метатега.",
  bad_url: "Нужен адрес канала, например https://dzen.ru/id/5e962f… или https://dzen.ru/name. Ссылка на статью не подойдет.",
  service_hold: "Проект остановлен, изменить канал нельзя.",
  owner_only: "Каналом управляет владелец проекта.",
  client_decides: "Клиент вошел в кабинет: теперь решает он. Обновите страницу.",
  support_forbidden: "В режиме поддержки изменения недоступны.",
};
export const dzenError = (e: unknown) => {
  const code = e && typeof e === "object" && "code" in e && typeof e.code === "string" ? e.code : "";
  return Object.hasOwn(ERRORS, code) ? ERRORS[code] : "Не получилось. Повторите позже.";
};
const BOT = "https://t.me/zen_sync_bot";
const out = { target: "_blank", rel: "noopener noreferrer" };

/** Дзен берет полные статьи лентой с сайта (DzenFeed), а пока ее не принял, посты из Telegram. Идет ли перенос, Echo AI не видит. */
export function DzenAccess({ onState, channel = null }: { onState?: (s: ChannelState) => void; channel?: string | null } = {}) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const [data, setData] = useState<Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [ready, setReady] = useState(false); // лента с сайта готова к заявке: перенос из Telegram уходит на второй план
  const [check, setCheck] = useState<DzenCheck | null>(null); // что показала последняя проверка метатега
  const tagRef = useRef<string | null | undefined>(null);
  const alive = useRef(false);
  const root = useRef<HTMLElement>(null);
  useHashAnchor("#dzen", root, !loading);

  // Ответы могут прийти в обратном порядке: чтение старше уже принятого ответа отбрасываем целиком,
  // у сохранения берем адрес всегда, а имя Telegram-канала только если оно новее
  const started = useRef(0), accepted = useRef(0);
  const receive = useCallback(async (run: () => Promise<Access>, kind: "read" | "refresh" | "save") => {
    const mine = ++started.current;
    const r = await run();
    if (!alive.current) return;
    const first = accepted.current === 0, old = mine < accepted.current;
    if (old && kind !== "save") return;
    accepted.current = Math.max(mine, accepted.current);
    if (r.check || r.setup?.tag !== tagRef.current) setCheck(r.check ?? null);
    tagRef.current = r.setup?.tag;
    setData((d) => ({ setup: r.setup, repo: r.repo, url: kind === "refresh" && d ? d.url : r.url, telegram: old && d ? d.telegram : r.telegram }));
    if (kind !== "refresh" || first) setUrl(r.url ?? "");
    if (first) setError(null); // первая загрузка могла не удасться, а этот ответ пришел
  }, []);
  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      await receive(() => api.getDzenAccess(), "read");
    } catch (e) {
      if (alive.current) setError(dzenError(e));
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [api, receive]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; };
  }, [load]);

  // Telegram подключили или отключили рядом: обновляем только имя канала, набранный адрес не трогаем
  const seen = useRef(channel);
  useEffect(() => {
    const before = seen.current;
    if (channel === null || before === channel) return;
    seen.current = channel;
    if (before === null) return;
    receive(() => api.getDzenAccess(), "refresh").catch(() => undefined);
  }, [api, channel, receive]);

  const refresh = useCallback(() => { receive(() => api.getDzenAccess(), "refresh").catch(() => undefined); }, [api, receive]);

  /** true: сервер принял. */
  async function act(run: () => Promise<Access>, done: string | null): Promise<boolean> {
    if (!owner || busy) return false;
    if (activeProject() !== me.client.id) {
      setError("Проект изменился. Обновите страницу.");
      return false;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await receive(run, "save");
      if (alive.current) setNotice(done);
      return true;
    } catch (e) {
      if (alive.current) setError(dzenError(e));
      return false;
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  const save = (e: FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return setError(ERRORS.bad_url);
    void act(() => api.saveDzenAccess(url.trim()), "Адрес сохранен.");
  };

  useChannelState(onState, data ? (data.url ? "active" : "none") : null, loading, false, data?.url ? data.url.replace("https://", "") : null, { url: data?.url, feed: data?.setup?.status === "accepted", asks: data?.setup?.ask && DZEN_ASKS[data.setup.ask] });
  return (
    <section className="card stack tg-card" id="dzen" ref={root} aria-labelledby="dzen-h">
      <div className="panel-title"><h2 id="dzen-h">Дзен</h2></div>
      {error && <Banner kind="crit">{error}</Banner>}
      {notice && <Banner kind="info">{notice}</Banner>}
      {!loading && !data && <div className="row"><button className="btn" onClick={() => void load()}>Повторить</button></div>}
      {data && <>
        {owner ? <form className="stack" onSubmit={save}>
          <h3>Шаг 1. Канал</h3>
          {!data.url && <p className="small muted">Канала еще нет? Создайте его в <a href="https://dzen.ru/" {...out}>Дзене</a>: он останется вашим. Потом вставьте сюда его адрес.</p>}
          <label htmlFor="dzen-url">Адрес канала в Дзене</label>
          <input id="dzen-url" className="input" type="text" inputMode="url" autoComplete="off" spellCheck={false} maxLength={500} placeholder="https://dzen.ru/…" value={url} disabled={busy} onChange={(e) => setUrl(e.target.value)} />
          <div className="row">
            <button className="btn" type="submit" disabled={busy || url.trim() === (data.url ?? "")}>{busy ? "Сохраняем…" : "Сохранить адрес"}</button>
            {data.url && <button className="btn ghost" type="button" disabled={busy} onClick={() => void act(() => api.removeDzenAccess(), "Адрес убран. Перенос постов отключают в самом Дзене.")}>Убрать адрес</button>}
          </div>
        </form> : <p className="small muted">Каналом управляет владелец проекта.</p>}
        {owner && <DzenKit key={me.client.id} channel={data.url} enough={(data.setup?.subscribers ?? 0) >= 10 || !!data.setup?.status} />}
        {data.url ? <DzenFeed key={data.url} setup={data.setup} repo={data.repo} refresh={refresh} check={check} owner={owner} busy={busy} act={act} telegram={data.telegram !== null} onReady={setReady} /> : <p className="small muted">Укажите адрес канала, и мы покажем следующие шаги.</p>}
        <details open={!ready} data-dzen-telegram>
          <summary>{data.setup?.status === "accepted" ? "Посты из Telegram" : ready ? "Пока лента не принята: посты из Telegram" : "Посты из Telegram"}</summary>
          <div className="stack">
            <p className="small muted">Пока Дзен не принял ленту с сайта, он может забирать посты из вашего Telegram-канала через своего бота. Echo AI этой связи не видит: проверьте в Дзене, что пост появился. Отдельной паузы здесь нет: выключите анонсы в строке Telegram, и в Дзен они тоже не попадут. Ваши собственные посты канала Дзен продолжит забирать. Остановить перенос целиком можно у его бота: команда <code>/changemode</code>, ручной режим.</p>
            {!data.telegram && <Banner kind="warn">Сначала подключите открытый Telegram-канал: Дзен берет посты оттуда.</Banner>}
            <ol className="tg-steps">
              <li>В Студии Дзена откройте «Настройки», «Кросспостинг», «Telegram» и скопируйте код.</li>
              <li>Отправьте код боту <a href={BOT} {...out}>@zen_sync_bot</a>.</li>
              <li>Добавьте этого бота администратором канала{data.telegram ? <> <a href={`https://t.me/${data.telegram}`} {...out}>@{data.telegram}</a></> : ""}. Права ему не нужны.</li>
              <li>Отправьте боту <code>/sync</code> и ссылку на Telegram-канал.</li>
              <li>Выберите автоматический режим командой <code>/changemode</code>: тогда в Дзен попадут все новые посты канала.</li>
            </ol>
          </div>
        </details>
      </>}
    </section>
  );
}
