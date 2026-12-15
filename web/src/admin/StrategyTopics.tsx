import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AdminStrategyTopics } from "../api/types";
import { Badge, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeys";
import { ActionError } from "./Totp";

/** Коды отказов загрузки набора тем (docs/STRATEGY.md, раздел 4) словами; номер темы и поле приходят от сервера. */
const CODES: Record<string, string> = {
  bad_body: "Неверный формат набора: разрешены только поля source, generator, brief_sha, topics",
  bad_source: "source должен быть manual или model",
  bad_value: "Неверное значение поля",
  no_topics: "В наборе нет тем",
  too_many: "Тем больше 200",
  too_large: "Набор больше 256 КБ",
  bad_topic: "Неверная тема: разрешены только cluster, query, intent, asset, reason, demand",
  bad_intent: "Намерение должно быть одним из: обучение, сравнение, покупка, навигация",
  required: "Поле обязательно",
  too_long: "Поле длиннее допустимого",
  bad_demand: "Неверный спрос: нужны count, month, checked_at, source wordstat и snapshot путь@sha256",
  demand_from_model: "В наборе от модели спрос не принимается: число модели не проверить",
  brief_mismatch: "Набор сделан не по текущему облачному брифу клиента: brief_sha не совпал",
  rate_limited: "Слишком много загрузок за сутки",
  no_site: "У клиента не сохранен сайт",
};

export function strategyTopicsErrorText(e: unknown): string {
  if (e instanceof ApiRequestError && CODES[e.code]) {
    const where = [e.data.index !== undefined ? `тема ${e.data.index + 1}` : "", e.data.field ? `поле ${e.data.field}` : ""].filter(Boolean).join(", ");
    return where ? `${CODES[e.code]} (${where}).` : `${CODES[e.code]}.`;
  }
  return aiKeyErrorText(e);
}

/** Набор тем стратегии и потолок статей в месяц для одного клиента (Issue #452). Раздел «Клиенты». */
export default function StrategyTopicsPanel({ clientId, name, onClose }: { clientId: string; name: string; onClose: () => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientStrategyTopics(clientId), [api, clientId]);
  const [view, setView] = useState<AdminStrategyTopics | null>(null);
  const [text, setText] = useState("");
  const [month, setMonth] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем набор тем" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить набор тем" hint={strategyTopicsErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;
  const monthValue = month ?? (v.month_articles === null ? "" : String(v.month_articles));

  async function run(fn: () => Promise<AdminStrategyTopics>, ok: string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setView(await fn());
      setDone(ok);
    } catch (e) {
      setError(strategyTopicsErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  function upload() {
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      setError("Текст не разбирается как JSON.");
      return;
    }
    void run(() => api.importClientStrategyTopics(clientId, body), "Набор загружен. Клиент увидит темы после пересборки стратегии.");
  }

  function saveMonth() {
    const n = monthValue.trim() === "" ? null : Number(monthValue);
    if (n !== null && (!Number.isInteger(n) || n < 1 || n > 60)) {
      setError("Потолок статей: целое число от 1 до 60 или пусто.");
      return;
    }
    void run(() => api.setClientStrategyMonth(clientId, n), "Потолок сохранен.");
  }

  return (
    <section className="card stack" aria-labelledby="st-title">
      <div className="panel-title">
        <h2 id="st-title">Стратегия: {name}</h2>
        {v.topic_set ? <Badge tone="ok">Набор загружен</Badge> : <Badge tone="warn">Набора нет</Badge>}
      </div>
      <p className="small">
        Сайт: {v.site ?? "не сохранен"}. Набор тем:{" "}
        {v.topic_set ? `${v.topic_set.count} тем, ${v.topic_set.source === "model" ? "от модели" : "ручной"}, загружен ${fmtDate(v.topic_set.imported_at)}` : "не загружен"}.
      </p>
      <p className="small">
        Текущий brief_sha облачного брифа (поставьте его в набор): <code data-testid="brief-sha">{v.brief_sha || "нет данных"}</code>
      </p>
      <div className="row">
        <label className="small" htmlFor={`st-month-${clientId}`}>
          Потолок статей в месяц (по договору; это потолок, а не цель)
        </label>
        <input id={`st-month-${clientId}`} inputMode="numeric" value={monthValue} maxLength={2} style={{ width: 64 }} onChange={(e) => setMonth(e.target.value)} />
        <button className="btn sm" disabled={busy} onClick={saveMonth}>
          Сохранить потолок
        </button>
      </div>
      <label className="small" htmlFor={`st-json-${clientId}`}>
        Набор тем в JSON (формат: docs/STRATEGY.md, раздел 4). Неверное поле отклоняет весь набор.
      </label>
      <textarea id={`st-json-${clientId}`} rows={8} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} />
      <ActionError error={error} onReauthDone={() => setError(null)} />
      {done && <p className="small">{done}</p>}
      <div className="row">
        <button className="btn primary sm" disabled={busy || !text.trim()} onClick={upload}>
          Загрузить набор
        </button>
        <button className="btn ghost sm" disabled={busy} onClick={onClose}>
          Закрыть
        </button>
      </div>
    </section>
  );
}
