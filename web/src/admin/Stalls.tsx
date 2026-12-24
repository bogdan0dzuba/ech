import { Link } from "react-router-dom";
import type { AdminQueueItem } from "../api/types";
import { Badge, Banner, LoadingBlock } from "../ui/kit";
import { domainOf } from "./clients/view";

const WHO: Record<AdminQueueItem["who"], string> = { client: "Ждем клиента", team: "За нами", system: "Ждем сервер" };

/** Возраст пункта очереди: часы до двух суток, дальше дни. */
export const queueAge = (hours: number): string => (hours < 1 ? "меньше часа" : hours < 48 ? `${hours} ч` : `${Math.floor(hours / 24)} дн.`);

/** Пункты очереди по клиентам: сервер прислал самое давнее первым, этот порядок остается и у клиентов, и у шагов. */
export function byClient(items: AdminQueueItem[]): AdminQueueItem[][] {
  const groups = new Map<string, AdminQueueItem[]>();
  for (const x of items) groups.set(x.client_id, [...(groups.get(x.client_id) ?? []), x]);
  return [...groups.values()];
}

/** «Что стоит» (Issue #626): один клиент одной карточкой, внутри все его остановки. Только чтение. undefined: еще читаем; null: не загрузилось. */
export default function Stalls({ items }: { items: AdminQueueItem[] | null | undefined }) {
  if (items === undefined) return <LoadingBlock rows={3} label="Загружаем, что стоит" />;
  if (items === null) return <Banner kind="crit">«Что стоит» не загрузилось. Нажмите «Повторить» в строке «Ждет решения» выше.</Banner>;
  if (items.length === 0) return <p className="card" role="status">По клиентам ничего не стоит.</p>;
  return (
    <section className="card stack" aria-labelledby="stalls-h">
      <h2 id="stalls-h">Что стоит по клиентам</h2>
      <p className="small muted">Сверху те, кто ждет дольше всех. Тестовых проектов здесь нет.</p>
      <ul className="cl-stalls">
        {byClient(items).map((steps) => {
          const { client_id, client_name, site_url } = steps[0];
          const domain = domainOf(site_url);
          return (
            <li key={client_id}>
              <div className="stack cl-tight">
                <Link className="cl-name" to={`/admin/clients/${encodeURIComponent(client_id)}`}>{domain ?? client_name}</Link>
                {domain === null ? <span className="small muted">сайт не указан</span>
                  : domainOf(client_name) !== domain && <span className="small muted">{client_name}</span>}
              </div>
              <ul>
                {steps.map((x) => (
                  <li key={x.step}>
                    <span className="row"><b>{x.title}</b> <Badge tone={x.who === "team" ? "warn" : undefined}>{WHO[x.who]}</Badge> <span className="small muted">{queueAge(x.hours)}</span></span>
                    {x.text && <div className="small muted">{x.text}</div>}
                  </li>
                ))}
              </ul>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
