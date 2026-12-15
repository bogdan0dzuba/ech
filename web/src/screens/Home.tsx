import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex, type SetupStep } from "../setup";
import { connectErrorText } from "../errors";
import { google, googleConnectErrorText, googleReturnNotice, googleVisible } from "../google";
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
  search_console: "/connect?step=google",
  ga4: "/connect?step=google",
  access: "/connect?step=access",
  brief: "/brief",
};

export default function Home() {
  const me = useMe();
  const api = useApi();
  // Возврат с подключения Яндекса (?connected=1) или Google (?connected=google) и ошибка ?connect_error=<код> (у Google еще &provider=google).
  // Читаем один раз и убираем из адреса.
  const [params, setParams] = useSearchParams();
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const err = params.get("connect_error");
    const fromGoogle = params.get("provider") === "google";
    if (params.get("connected") === "1") setNotice({ ok: true, text: "Яндекс подключен. Теперь выберите счетчик и сайт в мастере подключения." });
    else if (params.get("connected") === "google") setNotice(googleReturnNotice(me));
    else if (err) setNotice({ ok: false, text: (fromGoogle ? googleConnectErrorText(err) : connectErrorText(err)) ?? "" });
    else return;
    const rest = new URLSearchParams(params);
    rest.delete("connected");
    rest.delete("connect_error");
    rest.delete("provider");
    setParams(rest, { replace: true });
  }, [params, setParams, me]);
  const brief = useAsync(() => api.getBrief(), [api]);
  const articles = useAsync(() => api.listArticles(), [api]);
  // Нет ответа сервера по брифу (загрузка или сбой) = нет данных, а не «не заполнен».
  const steps = computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null });
  const stepLinks = STEP_LINKS;
  const waiting = articles.status === "ready" ? articles.data.filter((a) => a.status === "in_review").length : null;
  const ya = yandex(me);
  const st = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  const gg = google(me);
  const gst = CONNECTION_STATUS[gg?.status ?? "not_connected"];
  // Подключения по желанию (Метрика, Вебмастер, Google) не условие начала работы: в «осталось до запуска» они не входят.
  const required = steps.filter((s) => !s.optional);
  const left = required.filter((s) => s.state === "todo" || s.state === "attention").length;
  const unknown = required.filter((s) => s.state === "unknown").length;
  const optionalOpen = steps.filter((s) => s.optional && (s.state === "todo" || s.state === "attention")).length;
  const optionalNote = optionalOpen > 0 ? ` Подключений по желанию осталось: ${optionalOpen}, для начала работы они не нужны.` : "";
  return (
    <>
      <PageHead
        title={`Здравствуйте, ${me.user.display_name.split(" ")[0]}`}
        sub={`${left > 0 ? `Осталось шагов до запуска: ${left}. Пока данных о вашем сайте у нас нет, цифр на экране не будет.` : unknown > 0 ? `Шагов, которые мы точно знаем как невыполненные, нет. По ${unknown} шагам данных нет.` : "Все обязательные шаги запуска пройдены."}${optionalNote}`}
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
                  <div className="title">
                    {s.title}
                    {s.optional && (
                      <>
                        {" "}
                        <Badge plain>По желанию</Badge>
                      </>
                    )}
                  </div>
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
        {googleVisible(me) && (
          <div className="row-between">
            <div>
              <b>Google (Search Console и GA4)</b>
              <p className="small muted">Доступ только на чтение, по желанию. Отключить его можно в любой момент.</p>
            </div>
            <Badge tone={gst.tone}>{gst.label}</Badge>
          </div>
        )}
      </section>
    </>
  );
}
