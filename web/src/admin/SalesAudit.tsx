import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type SiteAudit } from "../api/types";
import { Badge, Banner, EmptyState, ErrorState, LoadingBlock, PageHead } from "../ui/kit";
import { useAlive } from "../ui/useAlive";
import { SectionClosedNotice } from "./AdminOnly";
import { aiKeyErrorText, fmtDateTime, isSectionClosed } from "./aiKeysModel";
import { saveBlob } from "./ledgerModel";
import SiteBot from "./SiteBot";

const POLL_MS = 3000;

export function salesAuditErrorText(e: unknown, pdf = false): string {
  if (e instanceof ApiRequestError) {
    switch (e.code) {
      case "bad_url":
        return "Нужен адрес сайта, например company.ru. Внутренние адреса, порты и логин в адресе не принимаются.";
      case "rate_limited":
        return pdf ? "Слишком много скачиваний подряд. Повторите позже." : "Слишком много проверок подряд. Один сайт можно проверить до трех раз в час. Повторите позже.";
      case "busy":
        return "Сейчас проверяется много сайтов. Повторите через минуту.";
      case "not_found":
        return "Этой проверки уже нет. Обновите страницу.";
      case "not_ready":
        return "Проверка еще идет. Отчет появится, когда она закончится.";
      case "site_unavailable":
        return "Сайт не открылся, отчета по нему нет. Проверьте его еще раз позже.";
      case "old_report":
        return "Это проверка прежнего вида, без публикаций. Проверьте сайт еще раз: появится новый отчет для клиента.";
      case "demo_pdf":
        return "В демонстрационном режиме нет файла проверки сайта.";
    }
  }
  return aiKeyErrorText(e);
}

const denied = (e: unknown) => e instanceof ApiRequestError && (e.status === 401 || e.status === 403);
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

/** Аудит для продаж: сотрудник вводит сайт потенциального клиента и скачивает PDF, чтобы отправить его самому.
 * leads: человеку открыты заявки, проверенный сайт можно сразу внести в «Продажи». */
export default function SalesAudit({ leads = false }: { leads?: boolean }) {
  const api = useApi();
  const alive = useAlive();
  const [items, setItems] = useState<SiteAudit[] | null>(null);
  const [loadError, setLoadError] = useState<unknown>(null);
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<{ e: unknown; pdf: boolean } | null>(null);
  const [saved, setSaved] = useState<{ id: string; domain: string; at: string; url: string; again: boolean } | null>(null);
  const request = useRef(0);

  const load = useCallback(async () => {
    const mine = ++request.current; // ответ на прежний запрос не затирает более новый список
    try {
      const next = await api.listSiteAudits();
      if (!alive.current || mine !== request.current) return;
      setItems(next);
      setLoadError(null);
    } catch (e) {
      if (alive.current && mine === request.current) setLoadError(e);
    }
  }, [api, alive]);

  useEffect(() => void load(), [load]);
  // Опрос, пока что-то проверяется или список не обновился после сбоя связи. Доступ закрыт: опрашивать незачем.
  useEffect(() => {
    if (items === null || !(items.some(running) || loadError !== null) || denied(loadError)) return;
    const t = setTimeout(() => void load(), POLL_MS);
    return () => clearTimeout(t);
  }, [items, loadError, load]);

  async function start(site: string, again: boolean) {
    if (busy || !site) return;
    setBusy("start");
    setError(null);
    setSaved(null);
    try {
      const r = await api.startSiteAudit(site, again);
      if (!alive.current) return;
      setUrl("");
      if (r.saved_at) setSaved({ id: r.id, domain: r.domain, at: r.saved_at, url: site, again });
      await load();
    } catch (err) {
      if (alive.current) setError({ e: err, pdf: false });
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function download(a: Pick<SiteAudit, "id" | "domain">, fixes = false) {
    if (busy) return;
    setBusy(fixes ? `${a.id}:fixes` : a.id);
    setError(null);
    try {
      const file = await (fixes ? api.getSiteAuditPdf(a.id, true) : api.getSiteAuditPdf(a.id));
      if (alive.current) saveBlob(file, `${fixes ? "pravki" : "audit"}-${a.domain}.pdf`);
    } catch (err) {
      if (alive.current) setError({ e: err, pdf: true });
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  if (isSectionClosed(loadError)) return <SectionClosedNotice />;
  return (
    <div className="stack-lg">
      <PageHead title="Аудит для продаж" sub="Проверим сайт потенциального клиента и соберем PDF, который можно ему отправить." />
      <section className="card stack" aria-label="Новая проверка">
        <form className="row" style={{ alignItems: "flex-end", flexWrap: "wrap" }} onSubmit={(e: FormEvent) => { e.preventDefault(); void start(url.trim(), false); }}>
          <div className="field" style={{ flex: "1 1 240px" }}>
            <label htmlFor="sales-audit-url">Сайт</label>
            <input id="sales-audit-url" className="input" inputMode="url" autoComplete="off" autoCapitalize="none" placeholder="company.ru" maxLength={300} value={url} onChange={(e) => setUrl(e.target.value)} />
          </div>
          <button className="btn admin" type="submit" disabled={busy !== null || !url.trim()}>{busy === "start" ? "Запускаем" : "Проверить сайт"}</button>
        </form>
        <p className="small faint" style={{ margin: 0 }}>
          Проверка идет до нескольких минут, страницу можно закрыть. В отчете: сколько статей на сайте и записей в Telegram и ВКонтакте сейчас, какие еще площадки есть и сколько публикаций будет с нами.
          Спроса, мест в поиске, ответов нейросетей и конкурентов в нем нет. «Правки сайта» это отдельный файл: его отдаем, когда клиент оплатил.
          Перед отправкой посмотрите, те ли Telegram-канал и сообщество ВКонтакте названы в отчете: мы берем их из ссылок на главной.
          Готовый отчет действует месяц: за это время тот же сайт второй раз не проверяем.
        </p>
        {saved && (
          <Banner kind="info">
            {saved.again ? `${saved.domain} проверяли меньше 15 минут назад, отчет свежий.` : `${saved.domain} уже проверяли ${fmtDateTime(saved.at)}. Отчет готов.`}
            <span className="row" style={{ marginTop: 10 }}>
              <button className="btn sm" type="button" disabled={busy !== null} onClick={() => void download(saved)}>{busy === saved.id ? "Готовим" : "Скачать готовый PDF"}</button>
              {!saved.again && <button className="btn ghost sm" type="button" disabled={busy !== null} onClick={() => void start(saved.url, true)}>Проверить заново</button>}
            </span>
          </Banner>
        )}
        {error !== null && <Banner kind="crit">{salesAuditErrorText(error.e, error.pdf)}</Banner>}
      </section>
      <SiteBot />
      {items === null && loadError === null && <LoadingBlock rows={3} />}
      {items === null && loadError !== null && <ErrorState title="Не удалось загрузить проверки" hint={salesAuditErrorText(loadError)} onRetry={() => { setLoadError(null); void load(); }} />}
      {items !== null && loadError !== null && <Banner kind="warn">Список не обновился. {salesAuditErrorText(loadError)}</Banner>}
      {items?.length === 0 && loadError === null && <EmptyState title="Проверок пока нет">Введите адрес сайта выше.</EmptyState>}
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
                      {a.pdf && <button className="btn nowrap" type="button" aria-label={`Скачать PDF: ${a.domain}`} disabled={busy !== null} onClick={() => void download(a)}>{busy === a.id ? "Готовим" : "Скачать PDF"}</button>}
                      {a.pdf && <button className="btn ghost sm nowrap" type="button" aria-label={`Правки сайта: ${a.domain}`} disabled={busy !== null} onClick={() => void download(a, true)}>{busy === `${a.id}:fixes` ? "Готовим" : "Правки сайта"}</button>}
                      {a.pdf && leads && <Link className="btn ghost sm nowrap" aria-label={`В заявки: ${a.domain}`} to={`/admin/leads?add=${encodeURIComponent(a.domain)}`}>В заявки</Link>}</td>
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
