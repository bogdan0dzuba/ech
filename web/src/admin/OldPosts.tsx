import { useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type SiteEditField, type SiteEditState } from "../api/types";
import { EditCard, type EditAct } from "../screens/SiteEditCard";
import { editErrorText, FIELD, isBusy } from "../screens/siteEditModel";
import { Banner, ErrorState, useAsync } from "../ui/kit";

const POLL_MS = 4000;
const POLL_MAX = 30;

/** Старые записи сайта клиента на WordPress (Issue #1590): сотрудник вставляет адрес, видит «было / станет», согласует. */
export default function OldPostsPanel({ clientId }: { clientId: string }) {
  const api = useApi();
  const own = useMemo(() => api.clientOldPosts(clientId), [api, clientId]);
  const q = useAsync(() => own.getOldPosts(), [own]);
  if (q.status === "loading") return null;
  if (q.status === "ready" && (q.data.reason === "no_site" || q.data.reason === "not_wordpress")) return null; // раздел только для WordPress
  return (
    <section className="stack" aria-label="Старые записи WordPress" data-role="old-posts-edit">
      <h3>Старые записи WordPress</h3>
      {q.status === "error" ? <ErrorState title="Не удалось загрузить правки записей" hint={editErrorText(q.error)} onRetry={q.retry} /> : <Body first={q.data} own={own} />}
    </section>
  );
}

/** Чего не хватает, чтобы править: сотрудник видит это до предпросмотра. */
function missing(s: SiteEditState): string | null {
  if (!s.available) return "Нет действующего доступа к WordPress: его подключают в «Подключениях» клиента.";
  if (!s.old.open) return "Доступ к сайту не открывает старые записи. Администратор сайта ставит отметку в плагине Echo AI Connect, затем владелец проекта нажимает «Проверить доступ»: шаги в «Подключениях» клиента, доступ к WordPress.";
  if (!s.old.allowed) return "Владелец проекта еще не разрешил править старые записи. Разрешение в «Подключениях», доступ к WordPress, «Прочитать и разрешить».";
  return null;
}

function Body({ first, own }: { first: SiteEditState; own: ReturnType<ReturnType<typeof useApi>["clientOldPosts"]> }) {
  const [s, setS] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [field, setField] = useState<SiteEditField>("title");
  const [value, setValue] = useState("");
  const polls = useRef(0);
  const working = s.edits.some((e) => isBusy(e.status));
  useEffect(() => {
    if (!working || busy || polls.current >= POLL_MAX) return;
    const timer = setTimeout(() => { polls.current += 1; own.getOldPosts().then(setS, () => setS((x) => ({ ...x }))); }, POLL_MS);
    return () => clearTimeout(timer);
  }, [s, working, busy, own]);

  const run = async (fn: () => Promise<SiteEditState>): Promise<boolean> => {
    setBusy(true); setProblem(null); polls.current = 0;
    try { setS(await fn()); return true; } catch (e) {
      setProblem(e instanceof ApiRequestError && e.code === "permission_off" ? "Владелец проекта выключил или еще не дал разрешение на старые записи. Ничего не изменено." : editErrorText(e));
      await own.getOldPosts().then(setS, () => undefined); // предложение могло истечь или его уже решили
      return false;
    } finally { setBusy(false); }
  };
  const lack = missing(s);
  const max = field === "title" ? s.limits.title_max : s.limits.excerpt_max;
  return (
    <>
      {lack ? <p className="small" role="status">{lack}</p> : (
        <form className="card stack" onSubmit={(e) => {
          e.preventDefault();
          void run(() => own.proposeOldPost({ url, field, value })).then((ok) => { if (ok) setValue(""); });
        }}>
          <label className="stack small">
            Адрес записи
            <input className="input" value={url} maxLength={1000} inputMode="url" autoComplete="off" onChange={(e) => setUrl(e.target.value)} />
          </label>
          <label className="stack small">
            Что менять
            <select className="input" value={field} onChange={(e) => setField(e.target.value as SiteEditField)}>
              <option value="title">{FIELD.title}</option>
              <option value="excerpt">{FIELD.excerpt}</option>
            </select>
          </label>
          <label className="stack small">
            Новое значение (до {max} знаков, одна строка, без тегов)
            <textarea className="input" rows={2} value={value} maxLength={max} onChange={(e) => setValue(e.target.value)} />
          </label>
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy || !url.trim() || !value.trim()}>{busy ? "Читаем сайт…" : "Показать предпросмотр"}</button>
            <span className="small muted">Сайт только прочитаем. За сутки правок: {s.limits.used_today} из {s.limits.per_day}.</span>
          </div>
        </form>
      )}
      {problem && <Banner kind="crit">{problem}</Banner>}
      {working && <Banner kind="info">Идет работа на сайте. Страница обновится сама.</Banner>}
      <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>
        {s.edits.map((e) => <EditCard key={e.id} item={e} owner enabled={s.old.allowed} busy={busy} onAct={(kind: EditAct, item) => void run(() => own.actOldPost(item, kind))} />)}
      </ul>
      {s.edits.some((e) => e.status === "verified") && <p className="small muted">Посетители увидят новое не сразу, если на сайте включен кеш страниц. Краткое описание показывает не каждая тема сайта.</p>}
    </>
  );
}
