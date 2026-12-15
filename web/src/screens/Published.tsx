import { useApi } from "../api/context";
import { errorText } from "../errors";
import { Badge, EmptyState, ErrorState, fmtDate, LoadingBlock, PageHead, useAsync } from "../ui/kit";
import { CHANNEL } from "./PublishingCard";
import { safeHttps } from "./ManualPublishing";

/** Вышедшие материалы: дата, площадка, ссылка. Без позиций, трафика и других показателей (Issue #317). */
export default function Published() {
  const api = useApi();
  const q = useAsync(() => api.listPublished(), [api]);
  if (q.status === "loading") return (<><PageHead title="Вышедшие материалы" /><LoadingBlock rows={4} label="Загружаем вышедшие материалы" /></>);
  if (q.status === "error") return (<><PageHead title="Вышедшие материалы" /><ErrorState title="Не удалось загрузить список" hint={errorText(q.error)} onRetry={q.retry} /></>);
  const { items } = q.data;
  return (
    <>
      <PageHead title="Вышедшие материалы" sub="Что уже опубликовано, где и когда. Мы показываем только факт выхода и ссылку: позиции в поиске и трафик здесь не обещаются." />
      {items.length === 0 ? (
        <EmptyState title="Пока ничего не вышло">Как только первая статья выйдет на сайт или в канал, она появится здесь со ссылкой.</EmptyState>
      ) : (
        <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Вышедшие материалы">
          {items.map((it) => {
            const link = safeHttps(it.url);
            return (
              <li key={`${it.article_id}-${it.channel}`} className="list-item" style={{ alignItems: "flex-start" }}>
                <div className="grow stack" style={{ gap: 4, minWidth: 0 }}>
                  <div className="title">{it.title}{it.withdrawn && <> <Badge tone="warn">Снята у нас</Badge></>}</div>
                  <div className="small muted">
                    {fmtDate(it.published_at)} · {CHANNEL[it.channel] ?? it.channel}{it.host ? ` · ${it.host}` : ""}{it.manual ? " · вручную" : ""}
                  </div>
                  {it.blog && <div className="small muted">Статья передана в блог. Страница откроется после ближайшего обновления блога, обычно в течение часа.</div>}
                  {link ? <a href={link} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: "anywhere" }}>{link}</a> : <span className="small muted">Ссылка не указана</span>}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}
