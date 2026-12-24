import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useApi } from "../api/context";
import { ApiRequestError, type SiteAudit } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { SectionClosedNotice } from "./AdminOnly";
import { aiKeyErrorText, fmtDateTime, isSectionClosed } from "./aiKeysModel";
import { saveBlob } from "./ledgerModel";

const POLL_MS = 3000;

export function salesAuditErrorText(e: unknown): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "bad_url":
        return "Нужен адрес сайта, например company.ru. Внутренние адреса, порты и логин в адресе не принимаются.";
      case "rate_limited":
        return "Слишком много проверок подряд. Один сайт можно проверить до трех раз в час. Повторите позже.";
      case "busy":
        return "Сейчас проверяется много сайтов. Повторите через минуту.";
      case "not_found":
        return "Этой проверки уже нет. Обновите страницу.";
      case "not_ready":
        return "Проверка еще идет. Отчет появится, когда она закончится.";
      case "site_unavailable":
        return "Сайт не открылся, отчета по нему нет. Проверьте его еще раз позже.";
      case "demo_pdf":
        return "В демонстрационном режиме нет файла проверки сайта.";
    }
  }
  return aiKeyErrorText(e);
}

const running = (a: SiteAudit) => a.status === "queued" || a.status === "running";

function state(a: SiteAudit): { tone?: "warn" | "crit"; label: string; note?: string } {
  if (a.status === "queued") return { label: "В очереди" };
  if (a.status === "running") return { label: "Проверяем", note: a.pages_checked ? `Страниц: ${a.pages_checked}${a.pages_total ? ` из ${a.pages_total}` : ""}` : undefined };
  if (a.status === "failed") return { tone: "crit", label: "Не вышло", note: a.error === "timeout" ? "Сайт не уложился во время. Проверьте его еще раз." : "Сбой на нашей стороне. Проверьте сайт еще раз." };
  if (a.pdf) return { label: "Готово" };
  if (a.site_status === "bot_check") return { tone: "warn", label: "Нет отчета", note: "Сайт показал проверку «вы не робот»." };
  if (a.site_status === "bad_response") return { tone: "warn", label: "Нет отчета", note: "Сайт ответил ошибкой." };
  return { tone: "warn", label: "Нет отчета", note: "Сайт не открылся." };
}

/** Аудит для продаж: сотрудник вводит сайт потенциального клиента и скачивает PDF, чтобы отправить его самому. */
export default function SalesAudit() {
  const api = useApi();
  const alive = useAlive();
  const [items, setItems] = useState<SiteAudit[] | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(async () => {
    try {
      const next = await api.listSiteAudits();
      if (!alive.current) return;
      setItems(next);
      setLoadError(null);
    } catch (e) {
      if (alive.current) setLoadError(e);
    }
  }, [api, alive]);

  useEffect(() => void load(), [load]);
  // Опрос только пока что-то проверяется; loadError в зависимостях: после сбоя связи опрос продолжается сам.
  useEffect(() => {
    if (!items?.some(running)) return;
    const t = setTimeout(() => void load(), POLL_MS);
    return () => clearTimeout(t);
  }, [items, loadError, load]);

  async function start(e: FormEvent) {
    e.preventDefault();
    if (busy || !url.trim()) return;
    setBusy("start");
    setError(null);
    try {
      await api.startSiteAudit(url.trim());
      if (!alive.current) return;
      setUrl("");
      await load();
    } catch (err) {
      if (alive.current) setError(err);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function download(a: SiteAudit) {
    if (busy) return;
    setBusy(a.id);
    setError(null);
    try {
      const file = await api.getSiteAuditPdf(a.id);
      if (alive.current) saveBlob(file, `audit-${a.domain}.pdf`);
    } catch (err) {
      if (alive.current) setError(err);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  if (isSectionClosed(loadError)) return <SectionClosedNotice />;
  return (
    <div className="stack-lg">
      <PageHead title="Аудит для продаж" sub="Проверим сайт потенциального клиента и соберем PDF, который можно ему отправить." />
      <section className="card stack" aria-label="Новая проверка">
        <form className="row" style={{ alignItems: "flex-end", flexWrap: "wrap" }} onSubmit={(e) => void start(e)}>
          <div className="field" style={{ flex: "1 1 240px" }}>
            <label htmlFor="sales-audit-url">Сайт</label>
            <input id="sales-audit-url" className="input" inputMode="url" autoComplete="off" autoCapitalize="none" placeholder="company.ru" maxLength={300} value={url} onChange={(e) => setUrl(e.target.value)} />
          </div>
          <button className="btn admin" type="submit" disabled={busy !== null || !url.trim()}>{busy === "start" ? "Запускаем" : "Проверить сайт"}</button>
        </form>
        <p className="small faint" style={{ margin: 0 }}>
          Проверка идет до нескольких минут, страницу можно закрыть. В отчете: оценка сайта, что мешает поиску и нейросетям, что исправить.
          Мест в поиске, ответов нейросетей и конкурентов в нем нет.
        </p>
        {error !== null && <Banner kind="crit">{salesAuditErrorText(error)}</Banner>}
      </section>
      {items === null && loadError === null && <LoadingBlock rows={3} />}
      {items === null && loadError !== null && <ErrorState title="Не удалось загрузить проверки" hint={salesAuditErrorText(loadError)} onRetry={() => { setLoadError(null); void load(); }} />}
      {items !== null && loadError !== null && <Banner kind="warn">Список не обновился. {salesAuditErrorText(loadError)}</Banner>}
      {items?.length === 0 && <EmptyState title="Проверок пока нет">Введите адрес сайта выше.</EmptyState>}
      {items !== null && items.length > 0 && (
        <div className="table-wrap">
          <table className="t" aria-label="Проверки сайтов">
            <thead>
              <tr><th>Сайт</th><th>Отчет</th><th>Когда</th><th>Кто</th></tr>
            </thead>
            <tbody>
              {items.map((a) => {
                const s = state(a);
                return (
                  <tr key={a.id}>
                    <td>{a.domain}</td>
                    <td>{!a.pdf && <Badge tone={s.tone}>{s.label}</Badge>}{s.note && <div className="faint small">{s.note}</div>}
                      {a.pdf && <button className="btn nowrap" type="button" aria-label={`Скачать PDF: ${a.domain}`} disabled={busy !== null} onClick={() => void download(a)}>{busy === a.id ? "Готовим" : "Скачать PDF"}</button>}</td>
                    <td className="nowrap">{fmtDateTime(a.created_at)}</td>
                    <td>{a.by ?? "нет данных"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
