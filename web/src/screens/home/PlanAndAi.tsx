import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import { aiSummary, planSummary } from "../../home";
import { fmtDate, plural } from "../../ui/kit";
import { BlockError, BlockLoading, useBlock } from "./block";

/** «План следующего месяца»: сколько тем и согласован ли. Согласование и правка тем на экране плана. */
export function PlanBlock({ owner }: { owner: boolean }) {
  const api = useApi();
  const q = useBlock(() => api.getStrategy(), [api]);
  const s = q.status === "ready" ? planSummary(q.data) : null;
  return (
    <section className="sec stack" aria-labelledby="plan-h" data-block="plan">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="plan-h">План следующего месяца</h2>
      </div>
      {q.status === "error" ? (
        <BlockError onRetry={q.retry} />
      ) : !s ? (
        <BlockLoading rows={1} label="Загружаем план" />
      ) : s.kind === "none" ? (
        <p className="small muted">План еще не собран.{s.reason ? ` ${s.reason.charAt(0).toUpperCase() + s.reason.slice(1)}${/[.!?]$/.test(s.reason) ? "" : "."}` : ""}</p>
      ) : (
        <p className="small" data-plan={s.approved ? "approved" : "waiting"}>
          {s.topics > 0 ? `В плане ${plural(s.topics, "тема", "темы", "тем")}. ` : "В плане пока нет тем. "}
          {s.approved
            ? `План согласован ${fmtDate(s.approvedAt)}.`
            : s.stale
              ? s.auto
                ? "После сборки изменились данные: план нужно собрать заново."
                : "После сборки изменились данные: план нужно собрать заново, затем согласовать."
              : s.topics > 0
                ? s.auto
                  ? "Согласуем его сами, если анкета «О компании» подтверждена."
                  : owner
                  ? "Ждет вашего согласования."
                  : "Ждет согласования владельцем проекта."
                : ""}
        </p>
      )}
      <div className="row">
        <Link className="btn sm" to="/strategy">
          Открыть план
        </Link>
      </div>
    </section>
  );
}

/** Мини-блок «Нейросети». Маршрут замеров закрыт в режиме поддержки (сервер отвечает 403): там не запрашиваем. */
export function AiBlock({ support }: { support: boolean }) {
  const api = useApi();
  const q = useBlock(() => api.getAiResults(), [api], !support);
  const s = q.status === "ready" ? aiSummary(q.data) : null;
  return (
    <section className="sec stack" aria-labelledby="ai-home-h" data-block="ai">
      <div className="panel-title" style={{ marginBottom: 0 }}>
        <h2 id="ai-home-h">Нейросети</h2>
        <Link className="small" to="/ai">
          Подробнее
        </Link>
      </div>
      {q.status === "off" ? (
        <p className="small muted">В режиме поддержки не показываются.</p>
      ) : q.status === "error" ? (
        <BlockError onRetry={q.retry} />
      ) : !s ? (
        <BlockLoading rows={1} label="Загружаем замеры нейросетей" />
      ) : s.kind === "ok" ? (
        <div className="stack" style={{ gap: 4 }} data-ai="ok">
          <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
            {s.rows.map((r) => (
              <li key={r.system} data-ai-system={r.system}>
                {r.title}: упомянули сайт в {r.mentioned} из {r.total} ответов (замер {fmtDate(r.date)})
              </li>
            ))}
          </ul>
          <p className="small muted" style={{ margin: 0 }}>
            Ответы с поиском на общие вопросы о вашей нише, по каждой системе отдельно; системы с малой выборкой не считаются.
          </p>
        </div>
      ) : s.kind === "no_search" ? (
        <p className="small muted" data-ai="no_search">
          Замер {fmtDate(s.date)} был без поиска: эта сводка считается по ответам с поиском. Подробности в разделе «Нейросети».
        </p>
      ) : s.kind === "no_conclusion" ? (
        <p className="small muted" data-ai="no_conclusion">
          Замер {fmtDate(s.date)} без вывода: полных ответов слишком мало. Результаты появятся после следующего замера.
        </p>
      ) : (
        <p className="small muted" data-ai="none">
          Готовим: замеры нейросетей пока не запущены, результаты появятся после первого замера. От вас ничего не нужно.
        </p>
      )}
    </section>
  );
}
