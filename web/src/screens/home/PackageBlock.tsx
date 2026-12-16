import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { PackageView } from "../../api/types";
import { monthFill, packageDone } from "../../home";
import { blockedArticles, type ArticlesLoad } from "../../overview";
import { fmtDate, Skeleton } from "../../ui/kit";
import { PackageMonths } from "../PackageCard";
import { MONTH_STATE_TEXT, PACKAGE_REASON_TEXT, remainingText } from "../packageText";
import { BlockError, BlockLoading, useBlock } from "./block";

/**
 * «Оплаченный пакет»: вышло из оплаченного за весь срок и полоса по месяцам. Размер пакета только из ответа сервера (#601).
 * Тариф не назначен: одна строка, без нулей. Ниже строка о статьях, которые ждут решения клиента (она была на прежнем «Обзоре»).
 */
export default function PackageBlock({ articles }: { articles: ArticlesLoad }) {
  const api = useApi();
  const q = useBlock(() => api.getPackage(), [api]);
  return (
    <section className="card stack" aria-labelledby="pkg-home-h" data-block="package">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="pkg-home-h">Оплаченный пакет</h2>
      </div>
      {q.status === "error" ? (
        <BlockError onRetry={q.retry} />
      ) : q.status === "ready" ? (
        <PackageBody v={q.data} />
      ) : (
        <BlockLoading rows={2} label="Загружаем пакет" />
      )}
      <ArticlesLine articles={articles} />
    </section>
  );
}

function PackageBody({ v }: { v: PackageView }) {
  if (!v.package) return <p className="small" data-testid="package-none">Пакет еще не назначен.</p>;
  const done = packageDone(v);
  const current = v.months.find((m) => m.state === "current");
  return (
    <div className="stack" style={{ gap: 10 }}>
      <p>
        {done ? (
          <strong data-testid="package-done">
            Вышло {done.published} из {done.obligation} статей
          </strong>
        ) : (
          remainingText(v)
        )}
        <span className="small muted">
          {" "}
          за весь срок: {fmtDate(v.package.started_on)} – {fmtDate(v.ends_on)}
          {current ? `, идет месяц ${current.n} из ${v.months.length}` : ""}.
        </span>
      </p>
      {v.months.length > 0 && (
        <ol className="home-months" aria-label="Статьи по месяцам пакета" style={{ gridTemplateColumns: `repeat(${v.months.length}, minmax(0, 1fr))` }}>
          {v.months.map((m) => {
            const f = monthFill(m);
            const text = m.published === null ? `Месяц ${m.n}: ${MONTH_STATE_TEXT[m.state]}` : `Месяц ${m.n}: вышло ${m.published} из ${m.due ?? "нет данных"}, ${MONTH_STATE_TEXT[m.state]}`;
            return (
              <li key={m.n} className={`home-month is-${m.state}`} title={text}>
                <span className="home-month-bar" aria-hidden="true">
                  {f !== null && <span style={{ width: `${Math.round(f * 100)}%` }} />}
                </span>
                <span className="sr-only">{text}</span>
              </li>
            );
          })}
        </ol>
      )}
      {done && v.totals && v.totals.remaining !== null && v.totals.remaining > 0 && !v.after_term && <p className="small muted">Осталось выпустить: {v.totals.remaining}.</p>}
      {v.after_term && <p className="small">{remainingText(v)}</p>}
      {v.reasons.length > 0 && (
        <ul className="small" style={{ margin: 0, paddingLeft: 18 }} aria-label="Почему вышло меньше, чем по графику">
          {v.reasons.map((r) => (
            <li key={r}>{PACKAGE_REASON_TEXT[r]}</li>
          ))}
        </ul>
      )}
      <details className="small">
        <summary>По месяцам</summary>
        <div style={{ marginTop: 8 }}>
          <PackageMonths view={v} />
        </div>
      </details>
    </div>
  );
}

function ArticlesLine({ articles }: { articles: ArticlesLoad }) {
  const waiting = articles.status === "ready" ? articles.data.filter((a) => a.status === "in_review").length : null;
  const blocked = blockedArticles(articles).length;
  return (
    <div className="row-between" style={{ borderTop: "1px solid var(--hover)", paddingTop: 10 }}>
      {waiting === null ? (
        articles.status === "failed" ? (
          <p className="small muted">Нет данных: не удалось загрузить статьи.</p>
        ) : (
          <Skeleton h={14} w="45%" />
        )
      ) : (
        <p className="small">{`${waiting > 0 ? `Ждут вашего решения: ${waiting}.` : "Статей, которые ждут вашего решения, нет."}${blocked > 0 ? ` Утверждены, но не выйдут: ${blocked}.` : ""}`}</p>
      )}
      <Link className="btn sm" to="/articles">
        Открыть статьи
      </Link>
    </div>
  );
}
