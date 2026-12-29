import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import type { VkAccess as Access, VkKeyPage } from "../api/types";
import { useMe } from "../auth/session";
import { isConnectionChanged } from "../expectedSite";
import { isOwner } from "../roles";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";
import { VK_CONSENT_TEXT, VK_CONSENT_VERSION, vkError, vkHidden, vkName, vkNumbered, vkPage, vkReason } from "../vkChannel";
import { useAsked } from "../ui/useAsked";
import { type ChannelState, useChannelState } from "./channelState";
import { useHashAnchor } from "../ui/useHashAnchor";

/** Сообщество ВКонтакте клиента: ключ сообщества вставляют один раз. Ключ живет только в поле ввода до отправки. */
export function VkAccess({ onState }: { onState?: (s: ChannelState) => void } = {}) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const [data, setData] = useState<Access | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState(false);
  const [key, setKey] = useState("");
  const [confirm, setConfirm] = useAsked(data?.version);
  const alive = useRef(false);
  const root = useRef<HTMLElement>(null);
  useHashAnchor("#vk", root, !loading);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const r = await api.getVkAccess();
      if (alive.current) setData(r);
    } catch (e) {
      if (alive.current) { setData(null); setError(vkError(e)); }
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    alive.current = true;
    void load();
    return () => { alive.current = false; };
  }, [load]);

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
      if (alive.current) { setError(vkError(e)); say?.(vkError(e)); }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const connect = (e: FormEvent) => {
    e.preventDefault();
    if (!key.trim()) return setError(vkReason("key_format"));
    void act(async () => {
      const r = await api.connectVk({ key: key.trim(), consent: true, consent_version: VK_CONSENT_VERSION });
      if (!alive.current) return;
      setData(r);
      setKey("");
      setForm(false);
      setNotice("Сообщество подключено, анонсы новых статей включены.");
    });
  };

  const check = () => act(async () => {
    const r = await api.checkVkAccess().catch((e) => {
      if (vkError(e) !== vkReason("rate_limited")) throw e;
      return null; // сразу после подключения: это не сбой
    });
    if (!alive.current) return;
    if (!r) return setNotice("Только что проверяли. Повторите через 10 секунд.");
    setData(r);
    if (r.problem) setError(vkReason(r.problem) ?? vkError(null));
    else if (r.status === "active") setNotice("Все в порядке.");
  });

  /** say: нажали выключатель свернутой строки, итог внутри карточки не виден. */
  const autopost = (enabled: boolean, say?: (text: string) => void) => act(async () => {
    const r = await api.setVkAutopost(enabled);
    if (!alive.current) return;
    setData(r);
    const done = r.autopost ? "Анонсы включены: придут для статей, которые выйдут с этого момента." : "Анонсы выключены. Вышедшие записи остаются на стене.";
    setNotice(done);
    say?.(done);
  }, say);

  const disconnect = () => act(async () => {
    const r = await api.disconnectVk(data?.version).catch(async (e) => {
      if (isConnectionChanged(e) && alive.current) {
        setConfirm(false);
        const now = await api.getVkAccess().catch(() => null); // показать, что подключено сейчас; ошибку покажет act
        if (now && alive.current) setData(now);
      }
      throw e;
    });
    if (!r.disconnected) throw new Error();
    if (!alive.current) return;
    setConfirm(false);
    await load();
    if (alive.current) setNotice("Сообщество отключено, ключ у нас стерт. Удалите его и в настройках сообщества.");
  });

  const gone = (!data && loading) || (vkHidden(data) && !(data && error));
  useChannelState(onState, data?.status ?? null, loading, gone && !loading, data?.group ?? null,
    { reason: data?.reason, muted: data?.autopost === false, busy, set: owner ? (on) => void autopost(on, toast) : undefined, url: data?.group_url });
  const live = data?.status === "active" || data?.status === "needs_action";
  const outdated = data !== null && data.consent_version !== VK_CONSENT_VERSION;
  if (gone) return null; // до ответа сервера карточка не мелькает, итог нажатия не пропадает
  return (
    <section className="card stack tg-card" id="vk" ref={root} aria-labelledby="vk-h">
      <div className="panel-title">
        <h2 id="vk-h">Сообщество ВКонтакте</h2>
        {data && <Badge tone={data.status === "active" ? "ok" : data.status === "needs_action" ? "warn" : undefined}>
          {data.status === "active" ? "Подключено" : data.status === "needs_action" ? "Нужно действие" : "Не подключено"}
        </Badge>}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {notice && <Banner kind="info">{notice}</Banner>}
      {!loading && !data && <div className="row"><button className="btn" onClick={() => void load()}>Повторить</button></div>}
      {!loading && data && <>
        {live && <p className="tg-now">
          <b>{data.group_url ? <a href={data.group_url} target="_blank" rel="noopener noreferrer">{data.group ?? "Сообщество"}</a> : data.group ?? "Сообщество"}</b>
          {data.checked_at && <span className="muted small"> проверено {fmtDate(data.checked_at)}</span>}
        </p>}
        {data.reason && data.reason !== "client" && <Banner kind={data.status === "needs_action" ? "warn" : "info"}>
          {vkReason(data.reason) ?? "Проверьте подключение сообщества."}
        </Banner>}
        {live && !form && (owner
          ? <label className="check-row tg-auto">
            <input type="checkbox" checked={data.autopost} disabled={busy} onChange={(e) => void autopost(e.target.checked)} />
            <span>Публиковать анонсы новых статей автоматически</span>
          </label>
          : <p className="small muted">{data.autopost ? "Анонсы новых статей публикуются автоматически." : "Автоматические анонсы выключены."}</p>)}
        {!live && !form && <p className="small muted">Сюда Echo AI будет публиковать анонсы статей от имени сообщества.</p>}
        {!owner && <p className="small muted">Сообществом управляет владелец проекта.</p>}

        {owner && form && <form className="stack" onSubmit={connect}>
          <ol className="tg-steps">
            <VkKeyLink />
            <li>
              <label htmlFor="vk-key">Скопируйте ключ сюда</label>
              <input id="vk-key" className="input" type="password" autoComplete="off" spellCheck={false} maxLength={2000} value={key} onChange={(e) => setKey(e.target.value)} />
              <p className="small muted">Ключ вставляйте только сюда: не присылайте его в письмах и чатах.</p>
            </li>
          </ol>
          <p className="small muted">{VK_CONSENT_TEXT}</p>
          <p className="small"><b>Автоматические анонсы включатся сразу после подключения.</b></p>
          {outdated && <Banner kind="warn">{vkReason("consent_outdated")}</Banner>}
          <div className="row">
            <button className="btn" type="submit" disabled={busy || outdated}>{busy ? "Проверяем…" : "Разрешить и подключить"}</button>
            <button className="btn ghost" type="button" disabled={busy} onClick={() => { setForm(false); setKey(""); setError(null); }}>Отмена</button>
          </div>
        </form>}

        {owner && !form && !confirm && <div className="row">
          {live && <button className="btn" disabled={busy} onClick={() => void check()}>Проверить</button>}
          <button className="btn" disabled={busy} onClick={() => { setForm(true); setNotice(null); setError(null); }}>
            {!live ? "Подключить ВКонтакте" : "Заменить ключ"}
          </button>
          {live && <button className="btn danger" disabled={busy} onClick={() => setConfirm(true)}>Отключить</button>}
        </div>}
        {owner && confirm && <Banner kind="warn">
          Отключить сообщество? Анонсы в нем больше не появятся.
          <div className="row">
            <button className="btn danger" disabled={busy} onClick={() => void disconnect()}>Да, отключить</button>
            <button className="btn" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
          </div>
        </Banner>}
      </>}
    </section>
  );
}

/** Шаги 1 и 2 из трех: ссылка на сообщество и страница его ключей. Номер короткого имени узнает сервер. */
function VkKeyLink() {
  const api = useApi();
  const [address, setAddress] = useState("");
  const [found, setFound] = useState<(VkKeyPage & { address: string }) | null>(null);
  const name = vkName(address);
  const ask = name !== null && !vkNumbered(name);
  useEffect(() => {
    if (!ask) return;
    let stop = false;
    const timer = window.setTimeout(() => {
      api.findVkPage(name) // серверу только разобранное имя: пробелы и невидимые знаки он режет иначе
        .catch((): VkKeyPage => ({ url: null, problem: "unknown" }))
        .then((r) => { if (!stop) setFound({ ...r, address }); });
    }, 600);
    return () => { stop = true; window.clearTimeout(timer); };
  }, [api, address, ask, name]);
  const answer = ask && found?.address === address ? found : null;
  const url = name === null ? null : ask ? answer?.url ?? null : vkPage(name);
  const words = name === null ? (address.trim() ? "Это не похоже на ссылку сообщества. Пример: vk.ru/club123." : null)
    : ask && !answer ? "Определяем номер сообщества…"
    : answer?.problem === "not_group" ? "Не нашли такое сообщество. Проверьте ссылку: нужно сообщество, а не личная страница."
    : answer?.problem ? "Не смогли узнать номер сообщества. Откройте ключи по шагам ниже." : null;
  const stuck = Boolean(answer && !answer.url); // прямой ссылки не будет: путь по меню открыт сразу
  async function copy() {
    try {
      await navigator.clipboard.writeText(url ?? "");
      toast("Скопировано");
    } catch {
      toast("Не удалось скопировать, выделите ссылку вручную");
    }
  }
  return (
    <>
      <li>
        <label htmlFor="vk-address">Вставьте ссылку на свое сообщество ВКонтакте</label>
        {/* Enter здесь не отправляет форму: ключа еще нет */}
        <input id="vk-address" className="input" placeholder="vk.ru/…" autoComplete="off" spellCheck={false} maxLength={200}
          value={address} onChange={(e) => setAddress(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") e.preventDefault(); }} />
        {words && <p className="small muted" role="status">{words}</p>}
      </li>
      <li>
        Создайте ключ.
        {url
          ? <div className="row">
            <a className="btn sm" href={url} target="_blank" rel="noopener noreferrer">Открыть ключи ВКонтакте</a>
            <button type="button" className="btn sm ghost" onClick={() => void copy()}>Скопировать ссылку</button>
          </div>
          : !stuck && <p className="small muted">Кнопка появится после ссылки на сообщество.</p>}
        <p className="small">Откройте в браузере, где вы вошли во ВКонтакте как администратор сообщества. Нажмите «Создать ключ», отметьте <b>только доступ к стене сообщества</b> и скопируйте ключ в поле ниже. Если открылась форма входа, войдите и откройте ссылку еще раз.</p>
        <details className="small" open={stuck || undefined}>
          <summary>Страница не открылась? Путь по меню</summary>
          <p>Откройте свое сообщество и пройдите по кнопкам. Это схема, а не снимок ВКонтакте.</p>
          <p className="vk-path"><b>Управление</b> → <b>Дополнительно</b> → <b>Работа с API</b> → <b>Ключи доступа</b> → <b>Создать ключ</b> → <b>☑ только стена</b></p>
        </details>
      </li>
    </>
  );
}
