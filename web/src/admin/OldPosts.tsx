import { useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type OldText, type SiteEditField, type SiteEditState } from "../api/types";
import { EditCard, type EditAct } from "../screens/SiteEditCard";
import { editErrorText, FIELD, isBusy } from "../screens/siteEditModel";
import { OldPostDraft } from "./OldPostDraft";
import type { ProposalGuard } from "./Proposal";
import { useLeaveGuard } from "./useLeaveGuard";
import { Banner, ErrorState, useAsync } from "../ui/kit";

const POLL_MS = 4000;
const POLL_MAX = 30;

/** Старые записи сайта клиента на WordPress (Issue #1590): сотрудник вставляет адрес, видит «было / станет», согласует. */
export default function OldPostsPanel({ clientId, guard }: { clientId: string; guard?: ProposalGuard }) {
  const inner = useRef<(() => boolean) | null>(null);
  const api = useApi();
  const own = useMemo(() => api.clientOldPosts(clientId), [api, clientId]);
  const q = useAsync(() => own.getOldPosts(), [own]);
  if (q.status === "loading") return null;
  if (q.status === "ready" && (q.data.reason === "no_site" || q.data.reason === "not_wordpress")) return null; // раздел только для WordPress
  return (
    <section className="stack" aria-label="Старые записи WordPress" data-role="old-posts-edit">
      <h3>Старые записи WordPress</h3>
      {q.status === "error" ? <ErrorState title="Не удалось загрузить правки записей" hint={editErrorText(q.error)} onRetry={q.retry} /> : <Body first={q.data} own={own} guard={guard ?? inner} />}
    </section>
  );
}

/** Чего не хватает, чтобы править: сотрудник видит это до предпросмотра. */
function missing(s: SiteEditState): string | null {
  if (!s.available) return "Нет действующего доступа к WordPress: его подключают в «Подключениях» клиента.";
  if (!s.old.open) return "Доступ к сайту не открывает старые записи. Администратор сайта ставит отметку в плагине Echo AI Connect, затем владелец проекта нажимает «Проверить доступ»: шаги в «Подключениях» клиента, доступ к WordPress.";
  if (!s.old.allowed) return "Правка старых записей у клиента выключена. Включает ее владелец проекта: «Подключения», доступ к WordPress, «Прочитать и разрешить».";
  return null;
}

function Body({ first, own, guard }: { guard: ProposalGuard; first: SiteEditState; own: ReturnType<ReturnType<typeof useApi>["clientOldPosts"]> }) {
  const [s, setS] = useState(first);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [url, setUrl] = useState("");
  const [field, setField] = useState<SiteEditField>("title");
  const [value, setValue] = useState("");
  const [draft, setDraft] = useState("");
  const [old, setOld] = useState<OldText | null>(null);
  // текст статьи пишут долго: пока его не показали предпросмотром, без вопроса он не пропадет
  const [shown, setShown] = useState("");
  const unsaved = draft.trim() !== "" && draft !== shown;
  guard.current = () => !unsaved || window.confirm("Новый текст статьи не сохранен. Уйти без него?");
  useLeaveGuard(guard);
  useEffect(() => () => { guard.current = null; }, [guard]);
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);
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
  const read = async () => {
    setBusy(true); setProblem(null);
    try { setOld(await own.readOldPost(url)); } catch (e) { setProblem(editErrorText(e)); }
    setBusy(false);
  };
  const lack = missing(s);
  const writing = field === "text";
  const linking = field === "link";
  const retiring = field === "merge" || field === "trash";
  const goes = linking || field === "merge"; // вместо текста нужен адрес страницы
  const max = field === "title" ? s.limits.title_max : s.limits.excerpt_max;
  return (
    <>
      {lack ? <p className="small" role="status">{lack}</p> : (
        <form className="card stack" onSubmit={(e) => {
          e.preventDefault();
          if (writing && !old) { void read(); return; }
          void run(() => own.proposeOldPost({ url, field, value: writing ? draft : value })).then((ok) => { if (ok && writing) setShown(draft); else if (ok && !goes) setValue(""); });
        }}>
          <label className="stack small">
            Адрес записи
            <input className="input" value={url} disabled={busy} maxLength={1000} inputMode="url" autoComplete="off" onChange={(e) => { setUrl(e.target.value); setOld(null); }} />
          </label>
          <label className="stack small">
            Что менять
            <select className="input" value={field} onChange={(e) => { const next = e.target.value as SiteEditField; if ((next === "link" || next === "merge") !== goes) setValue(""); setField(next); }}>
              <option value="title">{FIELD.title}</option>
              <option value="excerpt">{FIELD.excerpt}</option>
              <option value="link">{FIELD.link}</option>
              <option value="text">{FIELD.text}</option>
              <option value="merge">{FIELD.merge}</option>
              <option value="trash">{FIELD.trash}</option>
            </select>
          </label>
          {writing ? (
            !s.old.text ? <p className="small" role="status">{editErrorText(new ApiRequestError("text_permission", 409))}</p>
              : old ? <OldPostDraft old={old} value={draft} onChange={setDraft} />
                : <p className="small muted">Сначала прочитаем статью. Адрес, дата выхода и ссылки на нее останутся, видео, формы и скрипты тоже.</p>
          ) : retiring && s.old.retire ? (
            <p className="small" role="status">{editErrorText(new ApiRequestError(s.old.retire, 409))}</p>
          ) : field === "trash" ? (
            <p className="small muted">Крайний случай: по адресу статьи будет ошибка. Есть близкая по теме страница: лучше объединить. Статья слабая, но нужная: перепишите ее.</p>
          ) : field === "merge" ? (
            <>
              <label className="stack small">
                Куда поведет адрес: сильная статья или страница этого же сайта
                <input className="input" value={value} maxLength={1000} inputMode="url" autoComplete="off" onChange={(e) => setValue(e.target.value)} />
              </label>
              <p className="small muted">Прочитайте обе статьи. Полезное из слабой сначала перенесите в сильную: посетитель слабую больше не увидит.</p>
            </>
          ) : linking ? (
            <label className="stack small">
              Куда ведет ссылка: адрес страницы этого же сайта
              <input className="input" value={value} maxLength={1000} inputMode="url" autoComplete="off" onChange={(e) => setValue(e.target.value)} />
            </label>
          ) : (
            <label className="stack small">
              Новое значение (до {max} знаков, одна строка, без тегов)
              <textarea className="input" rows={2} value={value} maxLength={max} onChange={(e) => setValue(e.target.value)} />
            </label>
          )}
          {linking && <p className="small muted">Место в тексте подберем сами. Не подошло: отклоните и нажмите «Показать предпросмотр» еще раз, предложим другое.</p>}
          <div className="row">
            <button className="btn primary" type="submit" disabled={busy || !url.trim() || (writing ? !s.old.text || (old !== null && !draft.trim()) : retiring && s.old.retire ? true : field !== "trash" && !value.trim())}>{busy ? "Читаем сайт…" : writing && !old ? "Прочитать статью" : "Показать предпросмотр"}</button>
            <span className="small muted">Сайт только прочитаем. За сутки правок: {s.limits.used_today} из {s.limits.per_day}.</span>
          </div>
        </form>
      )}
      {problem && <Banner kind="crit">{problem}</Banner>}
      {working && <Banner kind="info">Идет работа на сайте. Страница обновится сама.</Banner>}
      <ul className="stack" style={{ listStyle: "none", padding: 0, margin: 0 }}>
        {s.edits.map((e) => <EditCard key={e.id} item={e} owner enabled={s.old.allowed} busy={busy} readText={own.oldPostText} onAct={(kind: EditAct, item, confirm) => void run(() => (confirm ? own.actOldPost(item, kind, true) : own.actOldPost(item, kind)))} />)}
      </ul>
      {s.edits.some((e) => e.status === "verified") && <p className="small muted">Посетители увидят новое не сразу, если на сайте включен кеш страниц. Краткое описание показывает не каждая тема сайта.</p>}
    </>
  );
}
