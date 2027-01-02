import { useState, type FormEvent } from "react";
import { useApi } from "../../api/context";
import { ApiRequestError, type IndexGate } from "../../api/types";
import { Badge, fmtDate, plural, useAsync } from "../../ui/kit";
import { aiKeyErrorText } from "../aiKeysModel";

const WHY: Record<string, (g: IndexGate) => string> = {
  no_yandex: () => "Яндекс у клиента не подключен.",
  few_pages: (g) => `Ждем ${plural(g.min_pages, "статью", "статьи", "статей")} старше ${g.min_age_days} дней, столько еще не вышло.`,
  no_data: (g) => `О ${plural(g.no_data ?? 0, "статье", "статьях", "статьях")} Яндекс за ${g.fresh_days} дней ничего не сказал.`,
};

/** Итог последнего расчета словами. «Мало данных» прежнюю тревогу не снимает. */
function Outcome({ g }: { g: IndexGate }) {
  if (!g.enabled) return <p className="small"><Badge>Не следим</Badge> У действующих клиентов с подключенным Яндексом проверка включается сама ночью, если ее не выключили здесь.</p>;
  if (g.state === null) return <p className="small"><Badge>Еще не считали</Badge> Итог появится после ближайшего ночного расчета.</p>;
  const closed = g.closed_since !== null;
  const counted = g.state !== "insufficient";
  return (
    <>
    <p className="small">
      <Badge tone={closed ? "crit" : counted ? "ok" : undefined}>{closed ? "Яндекс не берет новые статьи" : counted ? "В порядке" : "Мало данных"}</Badge>{" "}
      {counted ? `В поиске ${g.in_search ?? 0} из ${g.sample ?? 0} последних статей, это ${g.share ?? 0}%.` : WHY[g.reason ?? ""]?.(g) ?? "Причина этой версии кабинета неизвестна."}
      {closed && ` Тревога с ${fmtDate(g.closed_since)}, снимется при ${Math.min(100, g.min_share + g.reopen_margin)}%.`}
    </p>
    <p className="small muted">Расчет {fmtDate(g.evaluated_at)}, статьи старше {g.min_age_days} дней.</p>
    </>
  );
}

/** Пусто: порог по умолчанию (null). undefined: не число или вне пределов. */
export function threshold(text: string, [from, to]: [number, number]): number | null | undefined {
  const value = text.trim();
  if (value === "") return null;
  const n = /^\d{1,3}$/.test(value) ? Number(value) : NaN;
  return n >= from && n <= to ? n : undefined;
}

/** Берет ли Яндекс новые статьи клиента в поиск: итог и пороги тревоги команде (docs/INDEX-GATE.md). Выпуск сам не останавливается, паузу ставит человек. */
export function ClientIndexGate({ id, onPaused, onClose }: { id: string; onPaused: () => void; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getIndexGate(id), [api, id]);
  const [saved, setSaved] = useState<IndexGate | null>(null);
  const [share, setShare] = useState<string | null>(null);
  const [pages, setPages] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const g = saved ?? (q.status === "ready" ? q.data : null);
  if (!g) return (
    <div className="stack">
      {q.status === "loading" ? <p role="status">Загружаем…</p> : <p className="err" role="alert">Проверка не загрузилась.</p>}
      <div className="row">
        {q.status !== "loading" && <button type="button" className="btn sm" onClick={q.retry}>Повторить</button>}
        <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>
      </div>
    </div>
  );
  const shareText = share ?? String(g.custom.min_share ?? ""), pagesText = pages ?? String(g.custom.min_pages ?? "");

  async function act(work: () => Promise<IndexGate>, done: string) {
    setBusy(true);
    setError(null);
    setSaid(null);
    try {
      setSaved(await work());
      setSaid(done);
      return true;
    } catch (e) {
      setError(aiKeyErrorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save(enabled: boolean, done: string) {
    const min_share = threshold(shareText, g!.limits.min_share), min_pages = threshold(pagesText, g!.limits.min_pages);
    setSaid(null);
    if (min_share === undefined) return setError(`Доля: целое число от ${g!.limits.min_share.join(" до ")} или пусто.`);
    if (min_pages === undefined) return setError(`Статей: целое число от ${g!.limits.min_pages.join(" до ")} или пусто.`);
    if (await act(() => api.setIndexGate(id, { enabled, min_share, min_pages }), done)) { setShare(null); setPages(null); }
  }

  const pause = () => void act(async () => {
    // прошлый ответ мог потеряться: «уже на паузе» это то, чего просили
    await api.pauseClientPublishing(id, g.pause_reason).catch((e: unknown) => { if (!(e instanceof ApiRequestError && e.code === "already_paused")) throw e; });
    onPaused();
    return { ...g, publishing_paused: true };
  }, "Выпуск на паузе.");

  return (
    <div className="stack">
      <Outcome g={g} />
      {g.silent && <p className="small"><b>Ночного расчета и сообщений по этому проекту нет</b>: он тестовый, в архиве, скрыт, еще не выдан клиенту или обслуживание остановлено.</p>}
      {g.closed_since !== null && (g.publishing_paused
        ? <p className="small">Выпуск уже на паузе.</p>
        : <div className="stack">
            <p className="small">Выпуск идет. На паузе клиент увидит: «{g.pause_reason}»</p>
            <div className="row"><button type="button" className="btn danger sm" disabled={busy} onClick={pause}>Поставить выпуск на паузу</button></div>
          </div>)}
      <form className="stack" onSubmit={(e: FormEvent) => { e.preventDefault(); void save(g.enabled, "Пороги сохранены."); }} noValidate>
        <div className="row">
          <div className="field">
            <label htmlFor={`gate-share-${id}`}>Писать команде, если в поиске меньше, %</label>
            <input id={`gate-share-${id}`} className="input" inputMode="numeric" maxLength={3} style={{ maxWidth: 120 }} placeholder={String(g.defaults.min_share)} value={shareText} disabled={busy} onChange={(e) => setShare(e.target.value)} />
          </div>
          <div className="field">
            <label htmlFor={`gate-pages-${id}`}>Сколько последних статей смотреть</label>
            <input id={`gate-pages-${id}`} className="input" inputMode="numeric" maxLength={3} style={{ maxWidth: 120 }} placeholder={String(g.defaults.min_pages)} value={pagesText} disabled={busy} onChange={(e) => setPages(e.target.value)} />
          </div>
        </div>
        <p className="small muted">Пусто: обычные {g.defaults.min_share}% и {g.defaults.min_pages} статей. Выпуск проверка не останавливает.</p>
        <div className="row">
          {g.enabled && <button type="submit" className="btn primary sm" disabled={busy}>Сохранить</button>}
          <button type="button" className="btn sm" disabled={busy} onClick={() => void save(!g.enabled, g.enabled ? "Больше не следим." : "Следим, итог пересчитан.")}>{g.enabled ? "Не следить" : "Следить"}</button>
          <button type="button" className="btn ghost sm" onClick={onClose}>Закрыть</button>
        </div>
      </form>
      {said && <p className="small" role="status">{said}</p>}
      {error && <p className="err" role="alert">{error}</p>}
    </div>
  );
}
