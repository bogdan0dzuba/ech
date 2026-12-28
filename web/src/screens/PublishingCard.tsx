import { useEffect, useState } from "react";
import { useApi } from "../api/context";
import type { PublishingState } from "../api/types";
import { errorText } from "../errors";
import { isOwner } from "../roles";
import { useMe } from "../auth/session";
import { Badge, Banner, fmtDate, toast } from "../ui/kit";

export const CHANNEL: Record<string, string> = { site: "Сайт", tg: "Telegram", max: "Max", vk: "ВКонтакте", ok: "Одноклассники", dzen: "Дзен", threads: "Threads" };
const STATUS: Record<string, string> = { pending: "ждут", publishing: "публикуются", published: "вышли", failed: "с ошибкой", unknown: "нужна сверка" };

/** Куда уходят статьи, пауза и пределы в сутки (Issue #193). Паузу ставит и снимает только владелец. */
export function PublishingCard({ onPaused }: { onPaused?: (paused: boolean | "error" | null) => void } = {}) {
  const api = useApi();
  const owner = isOwner(useMe());
  const [state, setState] = useState<PublishingState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    api.getPublishing().then(
      (s) => alive && setState(s),
      (e) => alive && setError(errorText(e)),
    );
    return () => {
      alive = false;
    };
  }, [api]);

  // строка «Настроек» свернута: паузу называет и она
  const paused = state ? Boolean(state.paused) : error ? "error" : null;
  useEffect(() => onPaused?.(paused), [onPaused, paused]);

  async function act(run: () => Promise<PublishingState>, done: string) {
    setBusy(true);
    setError(null);
    try {
      setState(await run());
      setAsking(false);
      setReason("");
      toast(done);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card stack" aria-labelledby="pub-h">
      <div className="panel-title">
        <h2 id="pub-h">Публикации</h2>
        {state && <Badge tone={state.paused ? "warn" : undefined}>{state.paused ? "На паузе" : "Паузы нет"}</Badge>}
      </div>
      {error && <Banner kind="crit">{error}</Banner>}
      {!state && !error && <p className="small muted">Загружаем…</p>}
      {state && (
        <>
          <dl className="stack small" style={{ margin: 0 }}>
            <div><dt className="muted">Сайт</dt><dd style={{ margin: 0 }}>{state.site ? state.site.url : "Нет данных"}</dd></div>
            <div><dt className="muted">Предел в сутки</dt><dd style={{ margin: 0 }}>на сайт: {state.limits.site_per_day}, в каждый канал: {state.limits.channel_per_day}</dd></div>
            <div>
              <dt className="muted">Статьи по каналам</dt>
              <dd style={{ margin: 0 }}>
                {state.channels.length === 0
                  ? "Нет данных: публикаций еще не было"
                  : state.channels.map((c) => (
                      <div key={c.channel}>
                        {CHANNEL[c.channel] ?? c.channel}:{" "}
                        {Object.entries(c.counts).map(([k, n]) => `${STATUS[k] ?? k} ${n}`).join(", ")}
                      </div>
                    ))}
              </dd>
            </div>
          </dl>
          {state.paused && (
            <Banner kind="warn">
              Пауза с {fmtDate(state.paused.at)}: {state.paused.reason || "причина не указана"}.
              {state.paused.by === "admin" && " Паузу поставил администратор Echo AI, снять ее можем только мы."}
            </Banner>
          )}
          {!owner && <p className="small muted">Паузу ставит и снимает только владелец клиента.</p>}
          {owner && state.paused && state.paused.by !== "admin" && (
            <div className="row">
              <button className="btn primary" disabled={busy} onClick={() => void act(() => api.resumePublishing(), "Пауза снята")}>
                {busy ? "Снимаем…" : "Снять паузу"}
              </button>
            </div>
          )}
          {owner && !state.paused && !asking && (
            <div className="row">
              <button className="btn" onClick={() => setAsking(true)}>Поставить на паузу</button>
            </div>
          )}
          {owner && !state.paused && asking && (
            <div className="stack">
              <p className="small muted">Статьи не будут выходить, пока вы не снимете паузу. Уже опубликованное не удаляется.</p>
              <label className="small" htmlFor="pub-reason">Причина (обязательно)</label>
              <input id="pub-reason" value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} />
              <div className="row">
                <button className="btn danger sm" disabled={busy || !reason.trim()} onClick={() => void act(() => api.pausePublishing(reason), "Публикации на паузе")}>
                  {busy ? "Ставим…" : "Поставить на паузу"}
                </button>
                <button className="btn ghost sm" disabled={busy} onClick={() => setAsking(false)}>Отмена</button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
