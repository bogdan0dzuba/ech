import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import { vkAuthorizeUrl } from "../api/client";
import { ApiRequestError, type VkAccess as Access, type VkGroup } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { Badge, Banner, LoadingBlock } from "../ui/kit";

function vkError(e: unknown): string {
  const status = e instanceof ApiRequestError ? e.status : 0;
  if (status === 403) return "Нет разрешения на подключение или изменение доступа.";
  if (status === 409) return "Состояние доступа изменилось. Проверьте подключение заново.";
  if (status === 422) return "Не удалось подтвердить права на сообщество. Проверьте доступ и повторите.";
  if (status === 503) return "Подключение ВКонтакте временно недоступно.";
  return "Не удалось выполнить запрос. Обновите состояние и повторите позже.";
}

export function VkAccess({ onConnectionChanged }: { onConnectionChanged?: () => void }) {
  const api = useApi();
  const me = useMe();
  const owner = isOwner(me) && !me.support;
  const [params, setParams] = useSearchParams();
  const [data, setData] = useState<Access | null>(null);
  const [groups, setGroups] = useState<VkGroup[] | null>(null);
  const [group, setGroup] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const alive = useRef(false);

  useEffect(() => {
    alive.current = true;
    if (!owner) return () => { alive.current = false; };
    Promise.resolve().then(() => api.getVkAccess()).then(
      (r) => { if (alive.current) setData(r); },
      (e: unknown) => { if (alive.current) setError(vkError(e)); },
    );
    return () => { alive.current = false; };
  }, [api, owner]);

  useEffect(() => {
    if (!owner) return;
    const result = params.get("vk");
    if (result === null) return;
    if (result === "connected") setNotice("Авторизация завершена. Проверьте состояние и выберите сообщество.");
    else setError("Авторизация ВКонтакте не завершена. Повторите подключение.");
    const next = new URLSearchParams(params);
    next.delete("vk");
    setParams(next, { replace: true });
  }, [params, setParams, owner]);

  async function run(action: () => Promise<void>) {
    if (!owner || busy) return;
    if (activeProject() !== me.client.id) {
      setGroups(null); setGroup(""); setConfirm(false);
      setError("Проект изменился. Откройте настройки заново.");
      return;
    }
    setBusy(true); setError(null); setNotice(null);
    try { await action(); }
    catch (e) { if (alive.current) setError(vkError(e)); }
    finally { if (alive.current) setBusy(false); }
  }

  async function reload() {
    setBusy(true); setError(null); setGroups(null); setGroup(""); setConfirm(false);
    try {
      const r = await api.getVkAccess();
      if (alive.current) setData(r);
    } catch (e) { if (alive.current) setError(vkError(e)); }
    finally { if (alive.current) setBusy(false); }
  }

  if (!owner) return null;

  return <section className="card stack" aria-labelledby="vk-h">
    <div className="panel-title"><h2 id="vk-h">Сообщество ВКонтакте</h2>
      {data && <Badge tone={data.status === "connected" ? "ok" : "warn"}>
        {!data.available ? "Недоступно" : data.status === "connected" ? "Подключено" : data.status === "choose_group" ? "Выберите сообщество" : data.status === "needs_action" ? "Нужно действие" : "Не подключено"}
      </Badge>}
    </div>
    {!data && !error && <LoadingBlock rows={1} label="Загружаем подключение ВКонтакте" />}
    {error && <Banner kind="crit">{error}</Banner>}
    {notice && <Banner kind="info">{notice}</Banner>}
    {data && <>
      <p className="small muted">Подключение подтверждает доступ к сообществу. Автопубликация включается отдельно с разрешения владельца.</p>
      {data.group_id && <p>Сообщество: {data.group_id}</p>}
      {!data.available && <p>Подключение ВКонтакте сейчас не настроено.</p>}
      {!owner && <p className="small muted">Подключением управляет только владелец клиента.</p>}
      {owner && data.available && <div className="row">
        {data.status !== "connected" && data.status !== "choose_group" && <button className="btn primary" disabled={busy} onClick={() => void run(async () => {
          const r = await api.startVkAccess();
          if (alive.current && activeProject() === me.client.id) window.location.assign(vkAuthorizeUrl(r.url));
        })}>Подключить ВКонтакте</button>}
        {data.status !== "disconnected" && <button className="btn" disabled={busy} onClick={() => void run(async () => {
          const r = await api.getVkGroups();
          if (alive.current) { setGroups(r.groups); setGroup(""); setConfirm(false); }
        })}>Проверить права и выбрать сообщество</button>}
      </div>}
      {owner && groups && <div className="stack">
        {groups.length === 0 ? <p>Нет доступных сообществ. Проверьте права администратора во ВКонтакте.</p> : <>
          <label htmlFor="vk-group">Сообщество</label>
          <select id="vk-group" value={group} onChange={(e) => setGroup(e.target.value)}>
            <option value="">Выберите сообщество</option>
            {groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
          </select>
          <button className="btn primary" disabled={busy || !group} onClick={() => void run(async () => {
            if (!groups.some((g) => String(g.id) === group)) return;
            const r = await api.selectVkGroup(Number(group));
            onConnectionChanged?.();
            if (alive.current) { setData(r); setGroups(null); setGroup(""); setNotice("Сообщество выбрано."); }
          })}>Сохранить сообщество</button>
        </>}
      </div>}
      {owner && data.status !== "disconnected" && (confirm ? <Banner kind="warn">
        Отключить доступ к сообществу?
        <div className="row">
          <button className="btn danger" disabled={busy} onClick={() => void run(async () => {
            await api.disconnectVk();
            onConnectionChanged?.();
            const r = await api.getVkAccess();
            if (alive.current) { setData(r); setGroups(null); setGroup(""); setConfirm(false); setNotice("Доступ отключен."); }
          })}>Да, отключить</button>
          <button className="btn" disabled={busy} onClick={() => setConfirm(false)}>Отмена</button>
        </div>
      </Banner> : <button className="btn" disabled={busy} onClick={() => setConfirm(true)}>Отключить</button>)}
    </>}
    <button className="btn sm" disabled={busy} onClick={() => void reload()}>Обновить состояние</button>
  </section>;
}
