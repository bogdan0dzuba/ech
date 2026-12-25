import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError, type AuditLeadCounts } from "../api/types";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { ErrorState, LoadingBlock, useAsync } from "../ui/kit";
import { BusinessFinance } from "./BusinessFinance";
import "./v10-business.css";

const known = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;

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

/** «Сводка бизнеса» на «Еще» в «Финансах»: деньги и заявки. Клиенты и решения стоят на экране «Клиенты» (Issue #1206). */
export default function BusinessOverview() {
  const me = useMe();
  return (
    <div key={me.user.id + ":" + me.platform_role} className="business-overview">
      <div className="business-grid">
        <BusinessFinance overview />
        {hasSection(me, "leads") && <Sales />}
      </div>
    </div>
  );
}
