import { lazy, Suspense, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type Project } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { LoadingBlock } from "../ui/kit";
import { needed } from "../screenLoad";
import { clientLabel } from "../domain";

// Ввод кода живет в чанке админки: обычный клиент его не скачивает
const TotpReauth = lazy(() => needed(() => import("../admin/Totp")).then((m) => ({ default: m.TotpReauth })));

/** Назначение общего сайта команды: только суперадмин, с кодом. */
export function TeamSettings({ projects, onChanged }: { projects: Project[]; onChanged: () => void }) {
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const [current, setCurrent] = useState<string>();
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reauth, setReauth] = useState(false);
  const options = projects.filter((p) => p.role === "owner" && p.site_url && !p.hidden);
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
    setReauth(false);
    try {
      await api.setTeamProject(choice || null);
      setCurrent(choice);
      await refreshQuiet();
      onChanged();
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "reauth_required") setReauth(true);
      else setError("Не удалось подтвердить изменение. Обновите страницу и проверьте выбранный сайт.");
    } finally { setBusy(false); }
  }
  return <details>
    <summary>Настроить общий сайт команды</summary>
    <div className="stack">
      <p className="small">Кабинет этого сайта откроется на просмотр всем администраторам, даже без раздела «Клиенты». С этим разделом администратор и так видит все сайты.</p>
      {current !== undefined && <>
        <label>Сайт для команды
          <select style={{ width: "100%" }} disabled={busy} value={choice} onChange={(e) => setChoice(e.target.value)}>
            <option value="">Не предоставлять доступ</option>
            {current && !options.some((p) => p.id === current) && <option value={current} disabled>Ранее выбранный проект</option>}
            {options.map((p) => <option key={p.id} value={p.id}>{clientLabel(p.name, p.site_url)} · {p.slug}</option>)}
          </select>
        </label>
        <div><button type="button" className="btn" disabled={busy || choice === current} onClick={() => void save()}>
          {choice ? "Открыть просмотр команде" : "Закрыть общий доступ"}
        </button></div>
      </>}
      {reauth && (me.admin_mfa === "off"
        ? <p role="alert">Для этой настройки нужен код из приложения. Подключите его в разделе <Link to="/admin/security">«Защита входа»</Link>.</p>
        : <Suspense fallback={<LoadingBlock rows={1} />}>
            <TotpReauth onDone={() => setReauth(false)} text="Подтвердите вход кодом из приложения." hint="Затем нажмите кнопку еще раз, выбор сохранен." />
          </Suspense>)}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
