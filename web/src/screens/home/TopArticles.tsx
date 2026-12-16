import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { PublishedResults } from "../../api/types";
import { rangeText, topArticles } from "../../home";
import type { ArticlesLoad } from "../../overview";
import { safeHref } from "../aiVisibility";
import { plural } from "../../ui/kit";
import { BlockError, BlockLoading, useBlock } from "./block";

/**
 * «Статьи с наибольшим числом переходов из Google»: до пяти вышедших статей с наибольшими кликами Google за первые 28 дней после выхода.
 * Переходы из Яндекса по адресу статьи и заявки по странице входа сервер еще не отдает (#604, #608): так и пишем.
 * Маршрут /api/published/results закрыт в режиме поддержки: там блок не запрашивается.
 */
export default function TopArticles({ articles, support, google }: { articles: ArticlesLoad; support: boolean; google: boolean }) {
  const api = useApi();
  const q = useBlock(() => api.listPublishedResults(), [api], !support);
  return (
    <section className="card stack" aria-labelledby="top-h" data-block="top-articles">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="top-h">{google ? "Статьи с наибольшим числом переходов из Google" : "Самые результативные статьи"}</h2>
        <Link className="small" to="/published">
          Все вышедшие
        </Link>
      </div>
      {q.status === "off" ? (
        <p className="small muted">В режиме поддержки не показываются.</p>
      ) : q.status === "error" ? (
        <BlockError onRetry={q.retry} />
      ) : q.status === "ready" ? (
        <TopBody r={q.data} articles={articles} google={google} />
      ) : (
        <BlockLoading rows={3} label="Загружаем статьи" />
      )}
    </section>
  );
}

function TopBody({ r, articles, google }: { r: PublishedResults; articles: ArticlesLoad; google: boolean }) {
  if (r.items.length === 0) return <p className="small muted">Вышедших статей пока нет. Результаты появятся здесь после выхода первых статей.</p>;
  if (r.google !== "ok") {
    return (
      <p className="small muted">
        {google ? (
          <>
            Нет данных: переходы по статьям берем из Google Search Console, а она не подключена или требует действия. <Link to="/connect?step=google">Подключения</Link>
          </>
        ) : (
          // Google сервер не предлагает: о нем ни слова (как у плиток), только честное «нет данных»
          "Нет данных: переходы по каждой статье пока не считаются."
        )}
      </p>
    );
  }
  const titles = new Map(articles.status === "ready" ? articles.data.map((a) => [a.id, a.title]) : []);
  const top = topArticles(r, titles);
  if (top.length === 0) {
    return <p className="small muted">Чисел по статьям пока нет: переходы за первые 28 дней после выхода видны примерно через месяц после выхода статьи.</p>;
  }
  return (
    <>
      <ol className="list" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Статьи по переходам из Google">
        {top.map((a) => {
          const href = safeHref(a.url);
          return (
            <li key={a.id} className="list-item home-top" style={{ cursor: "default" }}>
              <div className="grow" style={{ minWidth: 0 }}>
                <div className="title home-top-title">{href ? <a href={href} target="_blank" rel="noopener noreferrer">{a.title}</a> : a.title}</div>
                <div className="small faint">{rangeText(a.from, a.to)}</div>
              </div>
              <div className="num" style={{ flexShrink: 0, textAlign: "right" }}>
                <strong>{a.clicks.toLocaleString("ru-RU")}</strong>
                <div className="small muted">{plural(a.clicks, "переход", "перехода", "переходов").replace(/^\S+\s/, "")}</div>
              </div>
            </li>
          );
        })}
      </ol>
      <p className="small faint">Переходы из Google за первые 28 дней после выхода статьи, по данным Search Console. Переходы из Яндекса и заявки по каждой статье пока не считаются.</p>
    </>
  );
}
