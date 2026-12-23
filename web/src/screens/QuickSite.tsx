import { useId, useRef, useState } from "react";
import { useApi } from "../api/context";
import type { Engine } from "../api/types";
import { useSession } from "../auth/session";
import { checkSiteUrl } from "../domain/url";
import { errorText } from "../errors";
import { expectedSite, isSiteChanged } from "../expectedSite";
import { engineFromProbe } from "../wizard";
import { Banner, toast } from "../ui/kit";
import { withContact } from "../ui/contact";

/**
 * Короткая форма адреса сайта прямо в карточке сервиса (Issue #437): Метрике, Вебмастеру и доступу нужен сайт,
 * но экран из-за этого не блокируется. Движок определяется пробой, если она ответила; иначе сохраняется «не знаю»,
 * и клиент уточнит его на шаге «Сайт». Пробы нет = «нет данных», а не догадка.
 */
export function QuickSite({ onSaved, autoFocus = false, hint = true }: { onSaved?: () => void; autoFocus?: boolean; hint?: boolean }) {
  const api = useApi();
  const { refresh, refreshQuiet } = useSession();
  const id = useId();
  const [url, setUrl] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const c = checkSiteUrl(url);
    if (!c.ok) {
      setError(c.message);
      input.current?.focus();
      return;
    }
    setError(null);
    setBusy(true);
    try {
      let engine: Engine | null = null;
      try {
        engine = engineFromProbe(await api.probeSite(c.url));
      } catch {
        /* проверка сайта недоступна или ограничена по частоте: сохраняем без нее */
      }
      await api.saveSite({ url: c.url, engine: engine ?? "unknown", metrika_counter_id: null, webmaster_host_id: null, expected: expectedSite(null) });
      await refresh();
      toast(engine ? "Сайт сохранен" : "Сайт сохранен. Движок уточните на шаге «Сайт»");
      onSaved?.();
    } catch (err) {
      setError(errorText(err));
      if (isSiteChanged(err)) void refreshQuiet().catch(() => undefined);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={submit} noValidate>
      {/* В строке «Сайт и движок» пояснение уже есть над формой: там подсказку не повторяем. */}
      {hint && <p className="small muted">Для этого подключения нужен адрес сайта. Укажите его здесь, остальное можно сделать позже.</p>}
      <div className="field">
        <label htmlFor={id}>Адрес сайта</label>
        <input ref={input} id={id} autoFocus={autoFocus} className={`input ${error ? "invalid" : ""}`} inputMode="url" autoComplete="url" placeholder="company.ru" value={url} onChange={(e) => setUrl(e.target.value)} aria-invalid={Boolean(error)} aria-describedby={error ? `${id}-err` : undefined} />
      </div>
      {error && (
        <p id={`${id}-err`} className="error-text" role="alert">
          {withContact(error)}
        </p>
      )}
      {busy && <Banner kind="info">Смотрим сайт и сохраняем: до полуминуты.</Banner>}
      <div className="row">
        <button className="btn primary" type="submit" disabled={busy}>
          {busy ? "Сохраняем…" : "Сохранить сайт"}
        </button>
      </div>
    </form>
  );
}
