import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex, type SetupStep } from "../setup";
import { connectErrorText } from "../errors";
import { Badge, Banner, PageHead, useAsync } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";

const STATE_LABEL: Record<SetupStep["state"], { label: string; tone?: "ok" | "warn" }> = {
  done: { label: "Готово", tone: "ok" },
  todo: { label: "Не сделано" },
  attention: { label: "Нужно действие", tone: "warn" },
  unknown: { label: "Нет данных" },
};

const STEP_LINKS: Partial<Record<SetupStep["id"], string>> = {
  site: "/connect?step=site",
  metrika: "/connect?step=metrika",
  webmaster: "/connect?step=webmaster",
  access: "/connect?step=access",
  brief: "/brief",
};

export default function Home() {
  const me = useMe();
  const api = useApi();
  // Возврат с подключения Яндекса: ?connected=1 или ?connect_error=<код>. Читаем один раз и убираем из адреса.
  const [params, setParams] = useSearchParams();
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const err = params.get("connect_error");
    if (params.get("connected") === "1") setNotice({ ok: true, text: "Яндекс подключен. Теперь выберите счетчик и сайт в мастере подключения." });
    else if (err) setNotice({ ok: false, text: connectErrorText(err) ?? "" });
    else return;
    const rest = new URLSearchParams(params);
    rest.delete("connected");
    rest.delete("connect_error");
    setParams(rest, { replace: true });
  }, [params, setParams]);
  const brief = useAsync(() => api.getBrief(), [api]);
  const articles = useAsync(() => api.listArticles(), [api]);
  // Нет ответа сервера по брифу (загрузка или сбой) = нет данных, а не «не заполнен».
  const steps = computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null });
  const stepLinks = STEP_LINKS;
  const waiting = articles.status === "ready" ? articles.data.filter((a) => a.status === "in_review").length : null;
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
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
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
      <section className="card stack" aria-labelledby="art-h">
        <div className="panel-title">
          <h2 id="art-h">Статьи</h2>
        </div>
        <div className="row-between">
          <p className="small muted">
            {waiting === null
              ? articles.status === "error"
                ? "Нет данных: не удалось загрузить статьи."
                : "Загружаем…"
              : waiting > 0
                ? `Ждут вашего решения: ${waiting}.`
                : "Статей, которые ждут вашего решения, нет."}
          </p>
          <Link className="btn sm" to="/articles">
            Открыть статьи
          </Link>
        </div>
      </section>
      <section className="card stack" aria-labelledby="conn-h">
        <div className="panel-title">
          <h2 id="conn-h">Подключения</h2>
        </div>
        <div className="row-between">
          <div>
            <b>Яндекс ID (Метрика и Вебмастер)</b>
            <p className="small muted">Доступ только на чтение. Отозвать его можно в любой момент.</p>
            {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
          </div>
          <Badge tone={st.tone}>{st.label}</Badge>
        </div>
      </section>
    </>
  );
}
