import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type Api, type Project } from "../api/types";
import { useSession } from "../auth/session";

type Overview = Awaited<ReturnType<Api["teamOverview"]>>;

/** Изолированный просмотр. Заголовок и cookie выбранного проекта вкладки не меняются. */
export function TeamOverview({ projectId }: { projectId: string }) {
  const api = useApi();
  const [data, setData] = useState<Overview | null>();
  useEffect(() => {
    let version = 0;
    const load = () => {
      const request = ++version;
      setData(undefined);
      if (document.hidden) return;
      api.teamOverview(projectId).then((item) => {
        if (request === version) setData(item.id === projectId ? item : null);
      }).catch(() => { if (request === version) setData(null); });
    };
    load();
    document.addEventListener("visibilitychange", load);
    window.addEventListener("pageshow", load);
    return () => {
      version++;
      document.removeEventListener("visibilitychange", load);
      window.removeEventListener("pageshow", load);
    };
  }, [api, projectId]);
  if (data === null) return <p role="alert">Общий сайт недоступен.</p>;
  if (data?.id !== projectId) return <p role="status">Проверяем доступ…</p>;
  return <article className="card stack">
    <h2>Обзор сайта команды</h2>
    <div><strong>{data.name}</strong><p style={{ overflowWrap: "anywhere" }}>{data.site_url}</p></div>
    <p>Статей опубликовано на сайте: <strong>{data.published_articles}</strong></p>
    <p className="muted small">Только просмотр. Подключения и настройки доступны владельцу сайта.</p>
  </article>;
}

export function TeamSettings({ projects, onChanged }: { projects: Project[]; onChanged: () => void }) {
  const api = useApi();
  const { refreshQuiet } = useSession();
  const [current, setCurrent] = useState<string>();
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const options = projects.filter((p) => p.role === "owner" && p.site_url);
  useEffect(() => {
    let live = true;
    api.teamSetting().then(({ project_id }) => {
      if (live) { setCurrent(project_id ?? ""); setChoice(project_id ?? ""); }
    }).catch(() => { if (live) setError("Не удалось получить настройки команды."); });
    return () => { live = false; };
  }, [api]);
  async function save() {
    if (busy || current === undefined || choice === current) return;
    setBusy(true);
    setError("");
    try {
      await api.setTeamProject(choice || null);
      setCurrent(choice);
      await refreshQuiet();
      onChanged();
    } catch (e) {
      setError(e instanceof ApiRequestError && e.code === "reauth_required"
        ? "Подтвердите вход кодом из приложения и повторите выбор."
        : "Не удалось подтвердить изменение. Обновите страницу и проверьте выбранный сайт.");
    } finally { setBusy(false); }
  }
  return <details>
    <summary>Настроить общий сайт команды</summary>
    <div className="stack">
      <p className="small">Все действующие и будущие администраторы увидят название, адрес и число опубликованных статей. Доступ к управлению сайтом не изменится.</p>
      {current !== undefined && <>
        <label>Сайт для команды
          <select style={{ width: "100%" }} disabled={busy} value={choice} onChange={(e) => setChoice(e.target.value)}>
            <option value="">Не предоставлять доступ</option>
            {current && !options.some((p) => p.id === current) && <option value={current} disabled>Ранее выбранный проект</option>}
            {options.map((p) => <option key={p.id} value={p.id}>{p.name} · {p.site_url} · {p.slug}</option>)}
          </select>
        </label>
        <div><button type="button" className="btn" disabled={busy || choice === current} onClick={() => void save()}>
          {choice ? "Открыть просмотр команде" : "Закрыть общий доступ"}
        </button></div>
      </>}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
