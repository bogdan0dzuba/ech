import { useState } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type AdminBaseline, type AdminClientBaseline, type BaselineItem, type BaselineSource } from "../api/types";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, useAsync } from "../ui/kit";
import { aiKeyErrorText } from "./aiKeysModel";

// Исходный срез показателей сайта клиента (решение 85, Issue #625): числа сайта до нашей первой статьи. Без запечатанного
// среза первая статья на сайт не выходит ни автоматически, ни вручную. Экран делает то же, что админ-API
// /api/admin/clients/{id}/baseline: начать, взять свежие числа «Здоровья сайта», записать «нет данных» с причиной из
// закрытого списка, задать контрольную страницу, запечатать. Обычно срез снимает система (решение 1313), здесь это делает
// человек. Причину «нет данных» выбирает человек: экран только
// подставляет предложенную сервером. Правила держит сервер и база.

const SOURCES: BaselineSource[] = ["indexing", "search", "goals", "speed"];

/** Отказы сервера словами (docs/CABINET.md, маршруты baseline). */
const CODES: Record<string, string> = {
  exists: "Срез этого адреса уже начат: обновите экран.",
  already_changed: "Сайт уже менялся нашей стороной: срез «до» снять поздно, публикации им не останавливаются.",
  site_missing: "У клиента не сохранен сайт.",
  sealed: "Срез уже запечатан и не меняется.",
  incomplete: "Не по всем источникам есть числа или запись «нет данных».",
  control_missing: "Задайте контрольную страницу или причину, почему ее нет.",
  control_one_of: "Нужна либо контрольная страница, либо причина, не обе.",
  bad_control_url: "Контрольная страница: нужен полный адрес http(s) без логина и пароля.",
  control_other_site: "Контрольная страница должна быть на сайте клиента.",
  bad_control_reason: "Неизвестная причина отсутствия контрольной страницы.",
  bad_reason: "Выберите причину «нет данных» из списка.",
  bad_origin: "Этот поставщик не дает такой показатель.",
  subject_mismatch: "Числа относятся не к тому объекту, что выбран в кабинете клиента.",
  not_found: "Среза или клиента нет: обновите экран.",
  baseline_moved: "Срез успел измениться (другой админ или вкладка): ниже его нынешний вид, проверьте и повторите.",
};

/** Итоги «Взять свежие числа» по источнику. */
const CAPTURE: Record<string, string> = {
  added: "числа взяты",
  no_data: "в «Здоровье сайта» чисел нет",
  stale: "числа устарели, сборщик давно не обновлял их",
  subject_changed: "числа относятся к другому объекту, чем выбран в кабинете (или объект не выбран)",
  target_version_required: "нужна версия целей",
};

export function baselineErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    if (CODES[e.code]) return CODES[e.code];
    if (e.code.startsWith("bad_numbers")) return "Числа не прошли проверку каталога «Здоровья сайта».";
  }
  return aiKeyErrorText(e);
}

/** Ярлык строки списка клиентов: нужен ли срез и сколько согласованных статей его ждут. */
export function baselineBadge(b: AdminClientBaseline): { label: string; tone?: "ok" | "warn" | "crit" } {
  const wait = b.waiting > 0 ? `, ждут статей: ${b.waiting}` : "";
  switch (b.state) {
    case "sealed":
      return { label: "Запечатан", tone: "ok" };
    case "draft":
      return { label: `Не запечатан${wait}`, tone: b.waiting > 0 ? "crit" : "warn" };
    case "none":
      return { label: `Не снят${wait}`, tone: b.waiting > 0 ? "crit" : "warn" };
    case "late":
      return { label: "Поздно: сайт уже менялся" };
    case "no_site":
      return b.waiting > 0 ? { label: `Нет сайта${wait}`, tone: "crit" } : { label: "Нет сайта" };
    default:
      return b.waiting > 0 ? { label: `Нет данных${wait}`, tone: "crit" } : { label: "Нет данных" };
  }
}

/** То же состояние, что сервер дает списку клиентов (site_baseline.list_states): строка списка обновляется без перезагрузки. */
export function listState(v: AdminBaseline): AdminClientBaseline {
  if (!v.site_url_now) return { state: "no_site", waiting: v.waiting };
  if (v.state === "sealed") return { state: "sealed", waiting: 0 }; // печать раньше изменения сайта (приемка PR 702, С1)
  if (v.changed) return { state: "late", waiting: 0 };
  return { state: v.state, waiting: v.waiting };
}

function fmtNumbers(it: BaselineItem, labels: Record<string, string> = {}): string {
  if (!it.data) return "";
  return Object.entries(it.data)
    .filter(([k, v]) => v !== null && k !== "leads_set")
    .map(([k, v]) => `${labels[k] ?? k}: ${v}`)
    .join("; ");
}

function captureText(next: AdminBaseline): string | null {
  const result = next.result;
  if (!result || typeof result !== "object" || Array.isArray(result)) return null;
  const parts = SOURCES.filter((s) => typeof (result as Record<string, unknown>)[s] === "string").map((s) => {
    const code = (result as Record<string, string>)[s];
    return `${next.hints[s]?.title ?? s}: ${CAPTURE[code] ?? code}`;
  });
  return parts.length ? parts.join("; ") : null;
}

/** Исходный срез одного клиента. Раздел «Клиенты». */
export default function BaselinePanel({ clientId, name, onClose, onChanged }: { clientId: string; name: string; onClose: () => void; onChanged?: (b: AdminClientBaseline) => void }) {
  const api = useApi();
  const q = useAsync(() => api.getClientBaseline(clientId), [api, clientId]);
  const [view, setView] = useState<AdminBaseline | null>(null);
  const [reasons, setReasons] = useState<Partial<Record<BaselineSource, string>>>({});
  const [controlUrl, setControlUrl] = useState("");
  const [controlReason, setControlReason] = useState("");
  const [askSeal, setAskSeal] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  if (q.status === "loading") return <LoadingBlock rows={2} label="Загружаем исходный срез" />;
  if (q.status === "error") return <ErrorState title="Не удалось загрузить исходный срез" hint={baselineErrorText(q.error)} onRetry={q.retry} />;
  const v = view ?? q.data;

  async function run(fn: () => Promise<AdminBaseline>, ok: (next: AdminBaseline) => string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const next = await fn();
      setView(next);
      setDone(ok(next));
      onChanged?.(listState(next));
    } catch (e) {
      setError(baselineErrorText(e));
      // часть шагов могла пройти (срез начат, а числа не взяты): показываем то, что сейчас на сервере
      try {
        const fresh = await api.getClientBaseline(clientId);
        setView(fresh);
        onChanged?.(listState(fresh));
      } catch {
        /* оставляем прежний вид и текст ошибки */
      }
    } finally {
      setBusy(false);
    }
  }

  /** Начать срез и сразу взять свежие числа: два шага сервера. Уже начатый срез (вторая вкладка, сбой второго шага)
   * не ошибка: берем числа в него. */
  function start() {
    void run(
      async () => {
        try {
          await api.startClientBaseline(clientId);
        } catch (e) {
          if (!(e instanceof ApiRequestError && e.code === "exists")) throw e;
        }
        return api.captureClientBaseline(clientId);
      },
      (next) => `Срез начат. ${captureText(next) ?? ""}`.trim(),
    );
  }

  const byKind = new Map(v.items.map((i) => [i.source, i] as const));
  const draft = v.state === "draft";
  const controlSet = Boolean(v.control.url || v.control.reason);
  const reasonFor = (s: BaselineSource) => reasons[s] ?? v.hints[s]?.suggest ?? "";
  const missingNoChoice = v.missing.filter((s) => !reasonFor(s));
  const wouldAllBeUnavailable = SOURCES.every((s) => (byKind.get(s) ? byKind.get(s)!.status === "unavailable" : true));

  function recordMissing() {
    void run(
      async () => {
        // перед записью перечитываем срез: если другой админ или вторая вкладка уже заполнили показатель, «нет
        // данных» по старому виду легло бы поверх свежих чисел (приемка PR 702, С4)
        const fresh = await api.getClientBaseline(clientId);
        if (fresh.state !== "draft" || fresh.missing.join() !== v.missing.join()) {
          setView(fresh);
          throw new ApiRequestError("baseline_moved", 409);
        }
        let next = v;
        for (const s of v.missing) {
          const h = v.hints[s];
          if (!h) continue;
          next = await api.addClientBaselineNoData(clientId, s, h.origin, h.record_subject, reasonFor(s));
        }
        return next;
      },
      () => "Записано «нет данных» с выбранными причинами.",
    );
  }

  function saveControl() {
    const url = controlUrl.trim();
    if (!url && !controlReason) return setError("Укажите адрес контрольной страницы или выберите причину, почему ее нет.");
    void run(() => api.setClientBaselineControl(clientId, url ? { control_url: url } : { control_reason: controlReason }), () => "Контрольная страница сохранена.");
  }

  function seal() {
    if (!askSeal) return setAskSeal(true);
    void run(() => api.sealClientBaseline(clientId), () => "Срез запечатан. Первая статья на сайт может выходить.").then(() => setAskSeal(false));
  }

  const badge = v.changed && v.state !== "sealed" ? { label: "Поздно", tone: undefined } : v.state === "sealed" ? { label: "Запечатан", tone: "ok" as const } : v.state === "draft" ? { label: "Черновик", tone: "warn" as const } : { label: "Не снят", tone: "warn" as const };

  return (
    <section className="card stack" aria-labelledby={`bl-title-${clientId}`}>
      <div className="panel-title">
        <h2 id={`bl-title-${clientId}`}>Исходный срез: {name}</h2>
        <Badge tone={badge.tone}>{badge.label}</Badge>
        <button className="btn ghost sm" disabled={busy} onClick={() => void run(() => api.getClientBaseline(clientId), () => "Обновлено.")}>
          Обновить
        </button>
        <button className="btn ghost sm" onClick={onClose}>
          Закрыть
        </button>
      </div>
      <p className="small muted">
        Числа сайта до нашей первой статьи, чтобы потом честно сравнить «до и после». Пока срез не запечатан, первая статья на сайт не выходит ни сама, ни вручную. Система снимает и печатает срез сама перед первой статьей; начатый здесь срез она не трогает, его нужно запечатать вам. После печати срез не изменить.
      </p>
      {error && <Banner kind="crit">{error}</Banner>}
      {done && <Banner kind="info">{done}</Banner>}
      {v.waiting > 0 && <Banner kind="warn">Согласованы и ждут выхода только из-за среза: {v.waiting}. Первая выйдет после печати.</Banner>}
      {!v.site_url_now && <p className="small">У клиента не сохранен сайт: срез снимать не с чего.</p>}
      {v.site_url_now && v.changed && v.state !== "sealed" && (
        <Banner kind="info">Сайт уже менялся нашей стороной: срез «до» снять поздно, публикации им не останавливаются.</Banner>
      )}
      {v.other_site_baselines > 0 && <p className="small muted">Срезов прежних адресов сайта: {v.other_site_baselines}. Они остаются историей и текущий адрес не открывают.</p>}

      {v.state === "none" && v.site_url_now && !v.changed && (
        <div className="row">
          <button className="btn primary sm" disabled={busy} onClick={start}>
            {busy ? "Снимаем…" : "Начать срез и взять числа"}
          </button>
          <span className="small muted">Адрес: {v.site_url_now}. Возьмем свежие числа из «Здоровья сайта», остальное отметите ниже.</span>
        </div>
      )}

      {v.state !== "none" && (
        <div className="table-wrap">
          <table className="t" aria-label="Источники среза">
            <thead>
              <tr>
                <th>Показатель</th>
                <th>Откуда</th>
                <th>В срезе</th>
                {draft && <th>Если данных нет</th>}
              </tr>
            </thead>
            <tbody>
              {SOURCES.map((s) => {
                const h = v.hints[s];
                const it = byKind.get(s);
                return (
                  <tr key={s}>
                    <td>{h?.title ?? s}</td>
                    <td>{h?.origin_title ?? ""}</td>
                    <td>
                      {it ? (
                        it.status === "ok" ? (
                          <span className="stack">
                            <span>Числа от {fmtDate(it.captured_at)}</span>
                            <span className="xs muted">{fmtNumbers(it, h?.metrics)}</span>
                          </span>
                        ) : (
                          <span>Нет данных: {v.reasons[it.reason ?? ""] ?? it.reason}</span>
                        )
                      ) : (
                        <Badge tone="warn">Не заполнено</Badge>
                      )}
                    </td>
                    {draft && (
                      <td>
                        {!it ? (
                          <select aria-label={`Причина: ${h?.title ?? s}`} value={reasonFor(s)} onChange={(e) => setReasons({ ...reasons, [s]: e.target.value })}>
                            <option value="">Выберите причину</option>
                            {Object.entries(v.reasons).map(([k, t]) => (
                              <option key={k} value={k}>
                                {t}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <span className="xs muted">заполнено</span>
                        )}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {draft && (
        <div className="stack">
          <div className="row">
            <button className="btn sm" disabled={busy} onClick={() => void run(() => api.captureClientBaseline(clientId), (next) => captureText(next) ?? "Готово.")}>
              Взять свежие числа еще раз
            </button>
            {v.missing.length > 0 && (
              <button className="btn primary sm" disabled={busy || missingNoChoice.length > 0} onClick={recordMissing}>
                Записать «нет данных» по незаполненным
              </button>
            )}
          </div>
          {v.missing.length > 0 && missingNoChoice.length > 0 && <p className="xs muted">Выберите причину у каждого незаполненного показателя.</p>}

          <h3>Контрольная страница</h3>
          <p className="small muted">Страница сайта, которую мы не меняем: по ней видно, что изменилось само, без наших статей.</p>
          {controlSet && (
            <p className="small">
              Сейчас: {v.control.url ?? v.control_reasons[v.control.reason ?? ""] ?? v.control.reason}
            </p>
          )}
          <div className="row">
            <label className="small" htmlFor={`bl-url-${clientId}`}>Адрес страницы</label>
            <input id={`bl-url-${clientId}`} value={controlUrl} maxLength={500} placeholder={v.site_url_now ? `${v.site_url_now}/...` : ""} onChange={(e) => { setControlUrl(e.target.value); if (e.target.value) setControlReason(""); }} />
            <label className="small" htmlFor={`bl-why-${clientId}`}>или причина</label>
            <select id={`bl-why-${clientId}`} value={controlReason} onChange={(e) => { setControlReason(e.target.value); if (e.target.value) setControlUrl(""); }}>
              <option value="">Нет</option>
              {Object.entries(v.control_reasons).map(([k, t]) => (
                <option key={k} value={k}>
                  {t}
                </option>
              ))}
            </select>
            <button className="btn sm" disabled={busy || (!controlUrl.trim() && !controlReason)} onClick={saveControl}>
              Сохранить
            </button>
          </div>

          <h3>Печать</h3>
          {v.missing.length === 0 && wouldAllBeUnavailable && (
            <Banner kind="warn">По всем четырем показателям нет данных. Срез можно запечатать, но границы пилота и критерий сравнения подтверждает владелец в задаче клиента (решение 85).</Banner>
          )}
          <div className="row">
            <button className="btn primary sm" disabled={busy || v.missing.length > 0 || !controlSet} onClick={seal}>
              {askSeal ? "Да, запечатать" : "Запечатать срез"}
            </button>
            {askSeal && (
              <button className="btn ghost sm" disabled={busy} onClick={() => setAskSeal(false)}>
                Отмена
              </button>
            )}
          </div>
          {askSeal && <Banner kind="warn">После печати срез не изменить и не удалить. Нажмите «Да, запечатать» еще раз.</Banner>}
          {(v.missing.length > 0 || !controlSet) && (
            <p className="xs muted">
              Для печати нужно: {[v.missing.length > 0 ? "числа или «нет данных» по каждому показателю" : "", !controlSet ? "контрольная страница или причина" : ""].filter(Boolean).join(", ")}.
            </p>
          )}
        </div>
      )}

      {v.state === "sealed" && (
        <p className="small">
          Запечатан {fmtDate(v.sealed_at)}. Контрольная страница: {v.control.url ?? v.control_reasons[v.control.reason ?? ""] ?? "нет"}.
          {v.gate === null ? " Публикации на сайт открыты." : ""}
        </p>
      )}
      {v.late && <Banner kind="warn">Срез запечатан позже первой нашей публикации: это не срез «до».</Banner>}
    </section>
  );
}
