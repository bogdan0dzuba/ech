import { lazy, Suspense, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type Api, type Project } from "../api/types";
import { NO_FILTERS, TeamContent, type TeamPlace } from "./TeamContent";
import { DayChart } from "../ui/DayChart";
import { KpiRow, KpiTile } from "../ui/KpiTile";
import { useMe, useSession } from "../auth/session";
import { ErrorState, LoadingBlock } from "../ui/kit";
import { needed } from "../screenLoad";

// Ввод кода живет в чанке админки: обычный клиент его не скачивает
const TotpReauth = lazy(() => needed(() => import("../admin/Totp")).then((m) => ({ default: m.TotpReauth })));

type Overview = Awaited<ReturnType<Api["teamOverview"]>>;

const denied = (e: unknown) => e instanceof ApiRequestError && [401, 403, 404].includes(e.status);

/** Изолированный просмотр. Заголовок и cookie выбранного проекта вкладки не меняются. */
export function TeamOverview({ projectId }: { projectId: string }) {
  const api = useApi();
  const [result, setResult] = useState<{ status: "loading" } | { status: "denied" } | { status: "error" } | { status: "ready"; data: Overview }>({ status: "loading" });
  const [place, setPlace] = useState<TeamPlace>({ view: "overview", article: null });
  const [filters, setFilters] = useState(NO_FILTERS);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let version = 0;
    // Возврат на вкладку проверяет доступ заново. До ответа открытая статья остается на месте, после отказа все скрываем.
    const load = () => {
      if (document.hidden) return;
      const request = ++version;
      api.teamOverview(projectId).then(
        (data) => { if (request === version) setResult(data.id === projectId ? { status: "ready", data } : { status: "denied" }); },
        (e: unknown) => { if (request === version) setResult({ status: denied(e) ? "denied" : "error" }); },
      );
    };
    load();
    document.addEventListener("visibilitychange", load);
    window.addEventListener("pageshow", load);
    return () => {
      version++;
      document.removeEventListener("visibilitychange", load);
      window.removeEventListener("pageshow", load);
    };
  }, [api, projectId, attempt]);
  if (result.status === "denied") return <p role="alert">Сайт недоступен.</p>;
  if (result.status === "error") return <ErrorState title="Не удалось загрузить сайт" hint="Проверьте связь и повторите."
    onRetry={() => { setResult({ status: "loading" }); setAttempt((n) => n + 1); }} />;
  if (result.status === "loading") return <p role="status">Проверяем доступ…</p>;
  const { data } = result;
  const trend = data.metrics.visits_trend;
  return <div className="stack-lg v10-home">
    <header className="v10-home-head">
      <div><h1>Обзор сайта команды</h1>
        <p className="small muted" style={{ overflowWrap: "anywhere" }}>{data.name} · {data.site_url} · Только просмотр</p>
      </div>
    </header>
    <TeamContent data={data} place={place} onPlace={setPlace} filters={filters} onFilters={setFilters}>
      <KpiRow label="Показатели сайта">
        <KpiTile label="Визиты" value={data.metrics.visits_28d?.toLocaleString("ru-RU") ?? "Нет данных"} foot="За 28 полных дней" />
        <KpiTile label="Опубликовано на сайте" value={String(data.published_articles)} foot="За все время" />
        <KpiTile label="Черновики" value={String(data.articles.filter((a) => a.status === "draft" || a.status === "in_review" || a.status === "revision_requested").length)} />
      </KpiRow>
      <section className="sec v10-chart">
        <h2>Визиты по дням</h2>
        {trend.some((d) => d.visits !== null)
          ? <DayChart days={trend.map((d) => d.day)} current={trend.map((d) => d.visits)} label="Визиты" ariaLabel="Визиты по дням" />
          : <p className="small muted">За последние 28 дней данных о визитах пока нет.</p>}
        <p className="small muted">Яндекс Метрика</p>
      </section>
    </TeamContent>
  </div>;
}

export function TeamSettings({ projects, onChanged }: { projects: Project[]; onChanged: () => void }) {
  const api = useApi();
  const me = useMe();
  const { refreshQuiet } = useSession();
  const [current, setCurrent] = useState<string>();
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reauth, setReauth] = useState(false);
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
      <p className="small">Все действующие и будущие администраторы увидят показатели сайта, тексты статей и черновики. Доступ к управлению сайтом не изменится.</p>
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
      {reauth && (me.admin_mfa === "off"
        ? <p role="alert">Для этой настройки нужен код из приложения. Подключите его в разделе <Link to="/admin/security">«Защита входа»</Link>.</p>
        : <Suspense fallback={<LoadingBlock rows={1} />}>
            <TotpReauth onDone={() => setReauth(false)} text="Подтвердите вход кодом из приложения." hint="Затем нажмите кнопку еще раз, выбор сохранен." />
          </Suspense>)}
      {error && <p role="alert">{error}</p>}
    </div>
  </details>;
}
