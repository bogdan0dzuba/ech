import { useEffect, useRef, useState } from "react";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import { ApiRequestError, type SocialAutopost, type SocialPlatform } from "../api/types";
import { useMe } from "../auth/session";
import { isOwner } from "../roles";
import { Banner } from "../ui/kit";

/** Согласие относится к конкретному проекту, сайту и доступу. */
export function ConnectSocialAutopost({ platform }: { platform: SocialPlatform }) {
  const me = useMe();
  if (!isOwner(me) || me.support) return null;
  return <OwnerAutopost key={`${me.user.id}:${me.client.id}:${me.site?.url ?? ""}:${platform}`} platform={platform} />;
}

function OwnerAutopost({ platform }: { platform: SocialPlatform }) {
  const api = useApi();
  const me = useMe();
  const name = platform === "vk" ? "ВКонтакте" : "Threads";
  const [data, setData] = useState<SocialAutopost | null>(null);
  const [confirm, setConfirm] = useState<{ target: string; version: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(false);
  function current() { return activeProject() === me.client.id; }
  function failure(e: unknown) {
    return e instanceof ApiRequestError && e.status === 409
      ? "Сайт или доступ изменился. Обновите состояние и подтвердите выбор заново."
      : "Не удалось изменить или проверить режим. Обновите состояние и повторите позже.";
  }
  useEffect(() => {
    alive.current = true;
    if (current()) Promise.resolve().then(() => current() ? api.getSocialAutopost(platform) : null).then(
      (r) => { if (alive.current && r) setData(r); },
      (e: unknown) => { if (alive.current) setError(failure(e)); },
    );
    return () => { alive.current = false; };
    // Ключ родителя меняется вместе с проектом и сайтом.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, platform]);

  async function refresh() {
    if (busy || !current()) return;
    setBusy(true); setConfirm(null); setError(null);
    try {
      const r = await api.getSocialAutopost(platform);
      if (alive.current) setData(r);
    } catch (e) { if (alive.current) { setData(null); setError(failure(e)); } }
    finally { if (alive.current) setBusy(false); }
  }

  async function save(enabled: boolean) {
    if (!current()) { setConfirm(null); setError("Проект изменился. Откройте настройки заново."); return; }
    if (busy || !data?.target || !data.consent_version) return;
    if (enabled && (!data.available || !confirm || confirm.target !== data.target || confirm.version !== data.consent_version)) return;
    setBusy(true); setError(null); setConfirm(null);
    try {
      const r = await api.setSocialAutopost(platform, { enabled, target: data.target, consent_version: data.consent_version });
      if (alive.current) setData(r);
    } catch (e) { if (alive.current) { setData(null); setError(failure(e)); } }
    finally { if (alive.current) setBusy(false); }
  }

  return <section className="card stack" aria-label={`Автопубликация в ${name}`}>
    <h2>Автопубликация в {name}</h2>
    <p className="small">По умолчанию анонсы размещаются вручную. При разрешении отправка возможна для новых статей после выхода на сайте, если площадка выбрана в брифе.</p>
    {data && <p className="small muted">{data.enabled ? "Автопубликация включена." : "Автопубликация выключена."}
      {!data.available && " Включение сейчас недоступно. Проверьте сайт и подключение."}
      {data.target && ` Получатель: ${data.target}.`}</p>}
    {error && <Banner kind="warn">{error}</Banner>}
    {data?.enabled && data.target && data.consent_version && <button className="btn" disabled={busy} onClick={() => void save(false)}>Выключить автопубликацию</button>}
    {data && !data.enabled && data.available && data.target && data.consent_version && !confirm &&
      <button className="btn" disabled={busy} onClick={() => setConfirm({ target: data.target!, version: data.consent_version })}>Включить автопубликацию</button>}
    {confirm && data?.available && data.target === confirm.target && data.consent_version === confirm.version && <Banner kind="warn">
      Разрешить автоматическую отправку новых анонсов в {name} получателю {confirm.target} после публикации статьи на сайте?
      <div className="row"><button className="btn primary" disabled={busy} onClick={() => void save(true)}>Да, разрешить</button>
        <button className="btn" disabled={busy} onClick={() => setConfirm(null)}>Отмена</button></div>
    </Banner>}
    <button className="btn sm" disabled={busy} onClick={() => void refresh()}>Обновить состояние</button>
  </section>;
}
