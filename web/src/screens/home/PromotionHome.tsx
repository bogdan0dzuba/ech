import { Link } from "react-router-dom";
import { useApi } from "../../api/context";
import type { Me } from "../../api/types";
import { helpUrl } from "../../help";
import { fmtDate, PageHead, useAsync } from "../../ui/kit";

/** Только текущее состояние от сервера. Не делаем выводов о допуске по календарю или наличию тарифа. */
export function currentPromotion(me: Me) {
  if (me.support) return undefined;
  const project = me.projects?.find((p) => p.id === me.client.id && p.current && (me.view_only || p.role === me.membership_role));
  if (project?.role === "owner" || me.view_only || project?.promotion === "paused") return project?.promotion;
  return undefined;
}

export function promotionHold(me: Me) {
  const state = currentPromotion(me);
  return state && state !== "enabled" && state !== "finishing" ? state : null;
}

function ScheduledStart() {
  const api = useApi();
  const result = useAsync(() => api.getPackage(), [api]);
  if (result.status === "loading") return <p role="status">Уточняем дату начала работ…</p>;
  const pkg = result.status === "ready" ? result.data.package : null;
  const date = pkg && !pkg.closed ? pkg.started_on : null;
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date) && Number.isFinite(Date.parse(date)) &&
    new Date(date).toISOString().slice(0, 10) === date) {
    return <p>Плановая дата начала работ — <time dateTime={date}>{fmtDate(date)}</time>.</p>;
  }
  return (
    <p>
      Дата начала работ пока недоступна. Ее можно уточнить у менеджера.{" "}
      <button type="button" className="btn sm" onClick={result.retry}>Проверить дату еще раз</button>
    </p>
  );
}

type Hold = NonNullable<ReturnType<typeof promotionHold>>;

const messages = {
  paused: ["Продвижение приостановлено", "Новые работы по сайту и публикации остановлены. Чтобы уточнить причину и срок возобновления, свяжитесь с менеджером."],
  setup: ["Продвижение не подключено", "Чтобы начать работу с этим сайтом, свяжитесь с менеджером."],
  awaiting_payment: ["Ждем подтверждения оплаты", "Если вы уже оплатили продвижение этого сайта, сообщите менеджеру."],
  completed: ["Продвижение завершено", "Новые статьи не готовятся. Для продолжения работы свяжитесь с менеджером."],
} satisfies Record<Exclude<Hold, "scheduled">, [string, string]>;

export function PromotionHome({ state, name }: { state: Hold; name: string }) {
  const scheduled = state === "scheduled";
  return (
    <div className="stack-lg">
      <PageHead title={name} />
      <section className="card stack" aria-labelledby="promotion-h">
        <h2 id="promotion-h">{scheduled ? "Начало продвижения запланировано" : messages[state][0]}</h2>
        {scheduled ? (
          <>
            <ScheduledStart />
            <p>До старта можно подготовить сайт и подключить аналитику. Подготовка и публикация новых статей пока не начались.</p>
          </>
        ) : (
          <p>{messages[state][1]}</p>
        )}
        <div className="row">
          {scheduled && <Link className="btn primary" to="/connect">Проверить подключения</Link>}
          <Link className={scheduled ? "btn" : "btn primary"} to={helpUrl("/", "")}>Связаться с менеджером</Link>
        </div>
      </section>
      <section className="stack" aria-labelledby="promotion-history-h">
        <h2 id="promotion-history-h">Данные сайта</h2>
        <p>Здесь можно посмотреть собранные показатели и историю публикаций.</p>
        <div className="row">
          <Link className="btn" to="/analytics">Аналитика</Link>
          <Link className="btn" to="/published">Вышедшие материалы</Link>
        </div>
      </section>
    </div>
  );
}
