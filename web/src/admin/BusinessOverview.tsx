import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLeadCounts } from "../api/types";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { ErrorState, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { SectionClosedNotice } from "./AdminOnly";
import { BusinessFinance } from "./BusinessFinance";
import "./v10-business.css";

const known = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
const count = (value: unknown) => known(value) ? value : "нет данных";

function Unavailable({ title, retry, error }: { title: string; retry: () => void; error?: Error }) {
  if (error instanceof ApiRequestError && (error.status === 401 || error.status === 403 || error.code === "account_changed")) return null;
  return <ErrorState title={title} onRetry={retry} />;
}

function LeadNumbers({ counts, refresh, sales }: { counts: AuditLeadCounts | undefined; refresh: () => void; sales: boolean }) {
  if (!counts || ![counts.new, counts.in_work, counts.done].every(known)) {
    return <Unavailable title="Нет данных по заявкам" retry={refresh} />;
  }
  return (
    <section className="business-panel business-sales" aria-label={sales ? "Заявки и продажи" : "Заявки аудита"}>
      <div className="business-panel-head">
        <h2>{sales ? "Заявки и продажи" : "Заявки аудита"}</h2>
        <Link to="/admin/leads">{sales ? "Доска" : "Все заявки"}</Link>
      </div>
      <div className="business-table">
        {([["Новые", counts.new], ["В работе", counts.in_work], ["Обработанные", counts.done]] as const).map(([label, value]) =>
          <div key={label}><span>{label}</span><strong>{value}</strong></div>)}
      </div>
      <button className="btn sm" onClick={refresh}>Обновить заявки</button>
    </section>
  );
}

// При выключенной доске доступны только счетчики аудита.
function AuditLeads({ refresh }: { refresh: () => void }) {
  const api = useApi();
  const q = useAsync(async () => {
    const page = await api.listAuditLeads();
    return page?.counts_incomplete ? undefined : page?.counts;
  }, [api]);
  if (q.status === "loading") return <LoadingBlock rows={1} label="Загружаем заявки" />;
  if (q.status === "error") return <Unavailable title="Не удалось загрузить заявки" retry={refresh} error={q.error} />;
  return <LeadNumbers counts={q.data} refresh={refresh} sales={false} />;
}

function Sales() {
  const api = useApi();
  // При отказе сервера не переходим на другой список.
  const q = useAsync(async () => {
    if (!api.getSales) return { enabled: false } as const;
    const index = await api.getSales();
    if (index?.enabled === false) return index;
    if (index?.enabled !== true) throw new ApiRequestError("bad_response", 502);
    return { enabled: true, counts: index.page?.counts_incomplete ? undefined : index.page?.counts } as const;
  }, [api]);
  if (q.status === "loading") return <LoadingBlock rows={1} label="Загружаем заявки" />;
  if (q.status === "error") return <Unavailable title="Не удалось загрузить заявки" retry={q.retry} error={q.error} />;
  return q.data.enabled ? <LeadNumbers counts={q.data.counts} refresh={q.retry} sales /> : <AuditLeads refresh={q.retry} />;
}

function Decisions() {
  const api = useApi();
  const q = useAsync(async () => {
    const data = await api.listAttention();
    return {
      counts: data?.counts_incomplete ? undefined : data?.counts, limit: data?.limit,
      exhausted: Array.isArray(data?.exhausted) ? data.exhausted.length : null,
    };
  }, [api]);
  if (q.status === "loading") return <LoadingBlock rows={1} label="Загружаем очередь" />;
  if (q.status === "error") return <Unavailable title="Не удалось загрузить очередь" retry={q.retry} error={q.error} />;
  const { counts: c, limit, exhausted } = q.data;
  if (!c) return <Unavailable title="Нет данных по очереди" retry={q.retry} />;
  const human = known(c.unknown) && known(c.unknown_needs_human) && c.unknown_needs_human <= c.unknown
    ? c.unknown_needs_human : null;
  const capped = exhausted !== null && exhausted > 0 && (!known(limit) || !limit || exhausted >= limit);
  const partial = ![c.unknown, human, c.failed, c.awaiting_needs_human, c.revision_requested, c.rejected, c.blog_files, exhausted].every(known);
  return (
    <section className="business-panel business-attention" aria-label="Требует внимания">
      <div className="business-panel-head"><h2>Требует внимания</h2><Link to="/admin/attention">Ждет решения</Link></div>
      <div className="business-table">
        <div><span>Публикации
          <small>Неясно, вышли ли — {count(c.unknown)}, из них требуют проверки сотрудником — {count(human)}</small>
          <small>Не вышли — {count(c.failed)} · Ожидают публикации и требуют решения — {count(c.awaiting_needs_human)}</small>
        </span></div>
        <div><span>Статьи
          <small>На доработке — {count(c.revision_requested)} · Отклонено — {count(c.rejected)}</small>
          <small>Согласованы и остались в очереди после выпуска всего объема — {capped && "не менее "}{count(exhausted)}</small>
        </span></div>
        <div><span>Файлы блога</span><strong>{count(c.blog_files)}</strong></div>
      </div>
      {exhausted !== null && exhausted > 0 && <p className="business-caption">Список этих статей находится в блоке «Остаток выпущен».</p>}
      {partial && <p className="business-caption">Часть данных недоступна. Обновите очередь, чтобы повторить запрос.</p>}
      <div className="business-actions"><button className="btn sm" onClick={q.retry}>Обновить очередь</button>
        <Link to="/admin/clients">Все клиенты</Link></div>
    </section>
  );
}

export default function BusinessOverview() {
  const me = useMe();
  const finance = hasSection(me, "finance");
  const sales = hasSection(me, "leads");
  const clients = hasSection(me, "clients");
  const currentSite = !!me.site?.url && !me.client.site_off;
  if (me.support || (!finance && !sales && !clients)) return <SectionClosedNotice />;
  return (
    <div key={me.user.id + ":" + me.platform_role} className="business-overview">
      <PageHead title="Обзор бизнеса">
        {clients && <Link className="btn" to="/admin/clients">Клиенты</Link>}
        {currentSite && <Link className="btn primary" to="/audit">Аудит сайта</Link>}
      </PageHead>
      <div className="business-grid">
        {finance && <BusinessFinance overview />}
        {clients && <Decisions />}
        {sales && <Sales />}
      </div>
    </div>
  );
}
