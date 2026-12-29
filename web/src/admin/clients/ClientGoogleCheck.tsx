import { useEffect, useRef, useState } from "react";
import { useApi } from "../../api/context";
import type { GoogleCheck } from "../../api/types";
import { errorText } from "../../errors";
import { withContact } from "../../ui/contact";
import { Badge, fmtDate, useAsync } from "../../ui/kit";

const NOTE_MAX = 400;
const Report = ({ url, name }: { url: string; name: string }) => <a className="btn sm" href={url} target="_blank" rel="noreferrer noopener">{name}</a>;

/** Санкции Google смотрит человек: по API их не узнать (docs/ADMIN.md, раздел 4г-1). Запись ставит паузу публикаций, «Пусто» паузу не снимает. */
export function ClientGoogleCheck({ id, onFound, onClose }: { id: string; onFound: () => void; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getGoogleCheck(id), [api, id]);
  const [marked, setMarked] = useState<(GoogleCheck & { paused_now: boolean }) | null>(null);
  const [found, setFound] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const d = marked ?? (q.status === "ready" ? q.data : null);
  // По ссылке из Telegram карточка открывается внизу страницы: показываем проверку целиком, а не ее первую строку
  const box = useRef<HTMLDivElement>(null), loaded = d !== null;
  useEffect(() => { if (loaded) box.current?.scrollIntoView?.({ block: "nearest" }); }, [loaded]);

  async function mark(result: "clean" | "found") {
    setBusy(true);
    setError(null);
    try {
      const r = await api.markGoogleCheck(id, result, result === "found" ? note : "");
      setMarked(r);
      setFound(false);
      setNote("");
      if (result === "found") onFound(); // пауза могла появиться и раньше нас: карточка покажет настоящую
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  if (!d && q.status === "loading") return <p role="status">Загружаем…</p>;
  if (!d) return <div className="stack">
    <p className="err" role="alert">Проверка не загрузилась.</p>
    <div className="row"><button type="button" className="btn sm" onClick={q.retry}>Повторить</button><button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button></div>
  </div>;
  const { links, last } = d;
  return (
    <div className="stack" ref={box}>
      {links ? <>
        <p className="small">Откройте оба отчета Search Console. Нет доступа? Попросите у клиента их снимки.</p>
        <div className="row"><Report url={links.actions} name="Меры, принятые вручную" /><Report url={links.security} name="Проблемы безопасности" /></div>
      </> : <p className="small">Сайт в Search Console не выбран. Попросите у клиента снимки двух отчетов: «Меры, принятые вручную» и «Проблемы безопасности».</p>}
      {last
        ? <p className="small">Прошлая проверка: {fmtDate(last.at)} <Badge tone={last.result === "found" ? "crit" : "ok"}>{last.result === "found" ? "Есть запись" : "Пусто"}</Badge>{last.note && <span className="block">{last.note}</span>}</p>
        : <p className="small muted">Еще не проверяли.</p>}
      {found ? <form className="stack" onSubmit={(e) => { e.preventDefault(); void mark("found"); }}>
        <label className="small" htmlFor={`google-${id}`}>Что написал Google</label>
        <textarea id={`google-${id}`} className="input" rows={3} maxLength={NOTE_MAX} autoFocus disabled={busy} value={note} onChange={(e) => setNote(e.target.value)} />
        <p className="small muted">Публикации встанут на паузу, этот текст клиент увидит как причину.</p>
        <div className="row">
          <button type="submit" className="btn danger sm" disabled={busy || !note.trim()}>{busy ? "Сохраняем…" : "Сохранить и поставить паузу"}</button>
          <button type="button" className="btn ghost sm" disabled={busy} onClick={() => { setFound(false); setError(null); }}>Отмена</button>
        </div>
      </form> : <div className="row">
        <button type="button" className="btn primary sm" disabled={busy} onClick={() => void mark("clean")}>{busy ? "Сохраняем…" : "Пусто"}</button>
        <button type="button" className="btn sm" disabled={busy} onClick={() => { setFound(true); setError(null); }}>Есть запись</button>
        <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>
      </div>}
      {marked && !found && <p className="small" role="status">{marked.last?.result !== "found" ? "Отмечено. Паузу публикаций это не снимает." : marked.paused_now ? "Записано, публикации на паузе." : "Записано. Публикации на паузе, которую команда поставила раньше: причина прежняя."}</p>}
      {error && <p className="err" role="alert">{withContact(error)}</p>}
    </div>
  );
}
