import { Link } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { hasSection } from "../roles";
import { Banner, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { SectionClosedNotice } from "./AdminOnly";
import { BusinessFinance } from "./BusinessFinance";

function Sales() {
  const api = useApi();
  const q = useAsync(() => api.listAuditLeads(), [api]);
  return (
    <section className="card stack">
      <h2><Link to="/admin/leads">Заявки аудита</Link></h2>
      {q.status === "loading" ? <LoadingBlock rows={1} label="Загружаем заявки" /> :
        q.status === "error" ? <Banner kind="crit">Не удалось загрузить заявки.</Banner> :
          <p>Новые — {q.data.counts.new} · В работе — {q.data.counts.in_work} · Обработанные — {q.data.counts.done}</p>}
    </section>
  );
}

function Decisions() {
  const api = useApi();
  const q = useAsync(() => api.listAttention(), [api]);
  return (
    <section className="card stack">
      <h2><Link to="/admin/attention">Ждет решения</Link></h2>
      {q.status === "loading" ? <LoadingBlock rows={1} label="Загружаем очередь" /> :
        q.status === "error" ? <Banner kind="crit">Не удалось загрузить очередь.</Banner> :
          <p>На доработке — {q.data.counts.revision_requested} · Отклонено — {q.data.counts.rejected} · Ошибки публикации — {q.data.counts.failed} · Файлы блога — {q.data.counts.blog_files}</p>}
      <Link to="/admin/clients">Все клиенты</Link>
    </section>
  );
}

export default function BusinessOverview() {
  const me = useMe();
  const finance = hasSection(me, "finance");
  const sales = hasSection(me, "leads");
  const clients = hasSection(me, "clients");
  if (!finance && !sales && !clients) return <SectionClosedNotice />;
  return (
    <div className="stack-lg">
      <PageHead title="Обзор бизнеса" />
      {finance && <BusinessFinance />}
      {sales && <Sales />}
      {clients && <Decisions />}
    </div>
  );
}
