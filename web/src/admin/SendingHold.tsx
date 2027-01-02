import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import type { PublisherGuard } from "../api/types";
import { Badge, Banner, toast } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { fmtDateTime } from "./aiKeysModel";
import { CHANGED, confirmText, formError, GUIDE_URL, holdErrorText, holdFailText, holdLead, IMPORTS, isGap, NOTE_MAX, NOT_READY, reasonText } from "./holdModel";
import { HoldAgain } from "./HoldAgain";
import { ActionError } from "./Totp";

function Guide({ children }: { children: string }) {
  return <a href={GUIDE_URL} target="_blank" rel="noopener noreferrer">{children}</a>;
}

const other = (a: PublisherGuard, b: PublisherGuard) => a.hold_since !== b.hold_since || a.hold_reason !== b.hold_reason;

/**
 * «Отправка остановлена» (Issue #2126): запрет публикатора после простоя или восстановления базы и его снятие.
 * Пока запрета нет, на его месте кнопка включения (Issue #2176). Можно ли снять, решает сервер. version: «Обновить» страницы перечитывает и блок.
 */
export default function SendingHold({ version, onChanged }: { version: number; onChanged: () => void }) {
  const api = useApi();
  const alive = useAlive();
  const [guard, setGuard] = useState<PublisherGuard | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [reading, setReading] = useState(false);
  const [note, setNote] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [withoutExt, setWithoutExt] = useState(false);
  const [saving, setSaving] = useState(false);
  const [holding, setHolding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const shown = useRef<PublisherGuard | null>(null);
  // номер последнего обращения: ответ чтения, начатого раньше, экран не меняет
  const last = useRef(0);

  /** Другой запрет, чем был на экране: прежние отметки относились не к нему. */
  const show = useCallback((next: PublisherGuard) => {
    const was = shown.current;
    shown.current = next;
    setGuard(next);
    if (was !== null && other(next, was)) {
      setConfirmed(false);
      setWithoutExt(false);
    }
  }, []);

  const gone = useCallback((text: string) => {
    toast(text);
    setNote("");
    setError(null);
    onChanged();
  }, [onChanged]);

  const read = useCallback(async () => {
    const turn = ++last.current;
    setReading(true);
    setFailed(null);
    try {
      const next = await api.getPublisherGuard();
      if (!alive.current || turn !== last.current) return;
      const was = shown.current;
      show(next);
      if (was?.held && !next.held) gone("Запрет уже снят");
      if (was && !was.held && next.held) onChanged(); // включился, пока экран открыт: итоги ниже уже не те
    } catch (e) {
      if (alive.current && turn === last.current) setFailed(holdErrorText(e));
    } finally {
      if (alive.current && turn === last.current) setReading(false);
    }
  }, [api, alive, show, gone, onChanged]);
  useEffect(() => void read(), [read, version]);

  async function release(ev: FormEvent) {
    ev.preventDefault();
    if (!guard || saving || holding) return;
    const wrong = formError(note, confirmed);
    setError(wrong);
    if (wrong) return;
    setSaving(true);
    setReading(false);
    last.current += 1;
    try {
      // отметка человека относится к тому запрету, который был на экране при нажатии (guard), а не к показанному потом
      const now = await api.getPublisherGuard();
      if (!alive.current) return;
      if (now.held && other(now, guard)) {
        show(now);
        return setError(CHANGED);
      }
      const next = now.held ? await api.releasePublisherGuard({ note: note.trim(), confirmed, without_ext: withoutExt }) : now;
      if (!alive.current) return;
      last.current += 1; // чтение, начатое до снятия («Обновить»), прежний запрет не вернет
      setReading(false);
      show(next);
      gone(now.held ? "Запрет снят, отправка продолжится" : "Запрет уже снят");
    } catch (e) {
      if (!alive.current) return;
      setError(holdErrorText(e));
      void read();
    } finally {
      if (alive.current) setSaving(false);
    }
  }

  /** Включить запрет, в том числе поверх действующего: сервер начнет его заново. */
  async function hold(windowFrom: string): Promise<string | null> {
    setHolding(true);
    setReading(false);
    last.current += 1;
    try {
      const next = await api.holdPublisherGuard({ window_from: windowFrom });
      if (!alive.current) return null;
      last.current += 1; // чтение, начатое до включения, «запрета нет» не вернет
      setReading(false);
      setFailed(null);
      setNote("");
      setError(null);
      show(next);
      toast("Запрет включен, отправка стоит");
      onChanged();
      return null;
    } catch (e) {
      if (alive.current) void read(); // ответ мог потеряться уже после включения
      return holdFailText(e);
    } finally {
      if (alive.current) setHolding(false);
    }
  }

  const unread = failed && !guard?.held && <Banner kind="crit">Не удалось узнать, стоит ли отправка: {failed} <button type="button" className="btn sm" disabled={reading} onClick={() => void read()}>Повторить</button></Banner>;
  if (!guard) return unread || null;
  const again = <HoldAgain lead={holdLead(guard)} held={guard.hold_since !== null} busy={saving || holding || reading} onHold={hold} />;
  // сбой чтения форму не убирает: набранное и отказ остаются на экране
  if (!guard.held) return <>{unread}<section className="card stack" aria-label="После восстановления базы">{again}</section></>;

  const skipExt = guard.missing_imports.includes("ext") && guard.imports.ext === null;
  const missing = guard.missing_imports.filter((x) => !(x === "ext" && skipExt && withoutExt));
  const busy = saving || holding || reading;
  return (
    <section className="card stack" id="hold" aria-label="Отправка остановлена">
      <div className="panel-title">
        <h2>Отправка остановлена</h2>
        <Badge tone="crit">Нужен человек</Badge>
      </div>
      <p>{reasonText(guard.hold_reason)} Стоят статьи, отчеты и письма клиентам, настройка и правка сайтов.</p>
      {failed && <Banner kind="crit">Состояние не обновилось: {failed}</Banner>}
      {guard.hold_since === null ? <><p>{NOT_READY}</p>{again}</> : (
        <>
          <dl className="kv">
            <dt>Остановлена</dt><dd>{fmtDateTime(guard.hold_since)}</dd>
            <dt>Посты под вопросом</dt><dd>вышедшие с {fmtDateTime(guard.window_from)}: сервер мог о них забыть</dd>
            <dt>Ждут сверки</dt><dd>{guard.restore_check}; выйдут только после сверки с площадкой</dd>
            {guard.unknown_needs_human > 0 && <><dt>Ждут решения</dt><dd><Link to="/admin/clients#decisions">{guard.unknown_needs_human}</Link></dd></>}
          </dl>
          <h3>1. Проверьте</h3>
          {again}
          {isGap(guard)
            ? <p>Сервер просто стоял? Переходите к шагу 2. <Guide>Подробности в инструкции</Guide></p>
            : <p>Посты за это время, отозванные доступы, паузы, удаления и решения клиентов: <Guide>весь список в инструкции</Guide>. После снятия статьи на согласовании сами не принимаются, их решает клиент.</p>}
          <h3>2. Загрузите статьи заново</h3>
          <ul>
            {(["release", "ext"] as const).map((x) => {
              const how = IMPORTS[x];
              return (
                <li key={x}>
                  {how.name}: {guard.missing_imports.includes(x)
                    ? <><b>нужно повторить</b>, <a href={how.url} target="_blank" rel="noopener noreferrer">{how.link}</a> на GitHub, {how.how}</>
                    : <>загружены {fmtDateTime(guard.imports[x]?.started_at)}</>}
                  {(guard.imports[x]?.missing ?? 0) > 0 && <><br /><b>Нет в базе клиентов: {guard.imports[x]?.missing}.</b> После восстановления заведите их заново и повторите загрузку, иначе их статьи не сверятся.</>}
                </li>
              );
            })}
          </ul>
          <p className="small muted">Загрузка годится час: снимайте запрет сразу после нее.</p>
          {skipExt && (
            <label className="check-row">
              <input type="checkbox" checked={withoutExt} disabled={busy} onChange={(e) => setWithoutExt(e.target.checked)} />
              <span>Доставка статей клиентов на этом сервере не настроена, загружать нечего</span>
            </label>
          )}
          <div className="row"><button type="button" className="btn sm" disabled={busy} onClick={() => { setError(null); void read(); }}>{reading ? "Проверяем…" : "Проверить снова"}</button></div>
          <h3>3. Снимите запрет</h3>
          <form className="stack" onSubmit={(e) => void release(e)} noValidate>
            <div className="field">
              <label htmlFor="hold-note">Что проверено</label>
              <textarea id="hold-note" className="input" rows={2} maxLength={NOTE_MAX} value={note} disabled={saving} onChange={(e) => setNote(e.target.value)} aria-describedby="hold-note-hint" />
              <span id="hold-note-hint" className="hint">Без имен и почт клиентов. Например: сервер перезагружали, копию не восстанавливали.</span>
            </div>
            <label className="check-row">
              <input type="checkbox" checked={confirmed} disabled={saving} onChange={(e) => setConfirmed(e.target.checked)} />
              <span>{confirmText(guard)}</span>
            </label>
            <div className="row">
              <button type="submit" className="btn admin" disabled={busy || missing.length > 0}>{saving ? "Снимаем…" : "Снять запрет"}</button>
              {missing.length > 0 && <span className="small muted">Сначала загрузите статьи, шаг 2.</span>}
            </div>
          </form>
          {/* вне формы: внутри поля кода своя форма, ее отправка сняла бы запрет без нажатия кнопки */}
          <ActionError error={error} onReauthDone={() => setError(null)} />
        </>
      )}
    </section>
  );
}
