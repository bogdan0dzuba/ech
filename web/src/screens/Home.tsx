import { Link } from "react-router-dom";
import { useMe } from "../auth/session";
import { computeSteps, yandex, type SetupStep } from "../setup";
import { Badge, PageHead } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";

const STATE_LABEL: Record<SetupStep["state"], { label: string; tone?: "ok" | "warn" }> = {
  done: { label: "Готово", tone: "ok" },
  todo: { label: "Не сделано" },
  attention: { label: "Нужно действие", tone: "warn" },
  unknown: { label: "Нет данных" },
};

export default function Home({ stepLinks = {} }: { stepLinks?: Partial<Record<SetupStep["id"], string>> }) {
  const me = useMe();
  const steps = computeSteps(me, { briefFilled: null });
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const left = steps.filter((s) => s.state === "todo" || s.state === "attention").length;
  const unknown = steps.filter((s) => s.state === "unknown").length;
  return (
    <>
      <PageHead
        title={`Здравствуйте, ${me.user.display_name.split(" ")[0]}`}
        sub={left > 0 ? `Осталось шагов до запуска: ${left}. Пока данных о вашем сайте у нас нет, цифр на экране не будет.` : unknown > 0 ? `Шагов, которые мы точно знаем как невыполненные, нет. По ${unknown} шагам данных нет.` : "Все шаги запуска пройдены."}
      />
      <section className="card stack" aria-labelledby="steps-h">
        <div className="panel-title">
          <h2 id="steps-h">Запуск</h2>
        </div>
        <ol className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {steps.map((s, i) => {
            const label = STATE_LABEL[s.state];
            const link = stepLinks[s.id];
            return (
              <li key={s.id} className="list-item" style={{ cursor: "default" }}>
                <span className="mono faint" aria-hidden="true">{i + 1}</span>
                <div className="grow">
                  <div className="title">{s.title}</div>
                  <div className="small muted">{s.note}</div>
                </div>
                <div className="row" style={{ flexShrink: 0 }}>
                  <Badge tone={label.tone}>{label.label}</Badge>
                  {link && s.state !== "done" && (
                    <Link className="btn sm" to={link}>
                      Открыть
                    </Link>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      </section>
      <section className="card stack" aria-labelledby="conn-h">
        <div className="panel-title">
          <h2 id="conn-h">Подключения</h2>
        </div>
        <div className="row-between">
          <div>
            <b>Яндекс ID (Метрика и Вебмастер)</b>
            <p className="small muted">Доступ только на чтение. Отозвать его можно в любой момент.</p>
          </div>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
      </section>
    </>
  );
}
