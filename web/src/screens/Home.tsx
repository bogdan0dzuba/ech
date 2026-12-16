import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, type SetupStep } from "../setup";
import { serviceViews, summary, useSkipped } from "../connections";
import { connectErrorText } from "../errors";
import { googleConnectErrorText, googleOffers, googleReturnNotice } from "../google";
import { Badge, Banner, PageHead, useAsync } from "../ui/kit";
import FirstDiagnostics from "./FirstDiagnostics";

const STATE_LABEL: Record<SetupStep["state"], { label: string; tone?: "ok" | "warn" }> = {
  done: { label: "Готово", tone: "ok" },
  todo: { label: "Не сделано" },
  attention: { label: "Нужно действие", tone: "warn" },
  unknown: { label: "Нет данных" },
  skipped: { label: "Пропущено" },
  // Сервер этот сервис пока не предлагает: не «не сделано» и не «нет данных».
  not_offered: { label: "Пока недоступно" },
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
    if (params.get("connected") === "1") setNotice({ ok: true, text: "Яндекс подключен. Теперь выберите счетчик и сайт на экране «Подключения»." });
    else if (params.get("connected") === "google") setNotice(googleReturnNotice(me));
    else if (err) setNotice({ ok: false, text: (fromGoogle ? googleConnectErrorText(err, googleOffers(me)) : connectErrorText(err)) ?? "" });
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
  const skipped = useSkipped(me.client.id);
  const steps = computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null, skipped });
  const stepLinks = STEP_LINKS;
  // Ближайший шаг: сначала обязательные, потом по желанию. Данных нет (unknown) не считается невыполненным.
  const open = steps.filter((x) => x.state === "todo" || x.state === "attention");
  const next = open.find((x) => !x.optional) ?? open[0] ?? null;
  const waiting = articles.status === "ready" ? articles.data.filter((a) => a.status === "in_review").length : null;
  // Строка «Подключено N из M» только из /api/me: доступ WordPress и блог требуют отдельных ответов, их состояние на экране «Подключения».
  const conn = serviceViews(me, skipped).filter((v) => v.id === "site" || v.id === "metrika" || v.id === "webmaster" || v.id === "google");
  const sum = summary(conn);
  // Подключения по желанию (Метрика, Вебмастер, Google) не условие начала работы: в «осталось до запуска» они не входят.
  const required = steps.filter((s) => !s.optional);
  const left = required.filter((s) => s.state === "todo" || s.state === "attention").length;
  const unknown = required.filter((s) => s.state === "unknown").length;
  const optionalOpen = steps.filter((s) => s.optional && (s.state === "todo" || s.state === "attention")).length;
  const optionalNote = optionalOpen > 0 ? ` Подключений по желанию осталось: ${optionalOpen}, для начала работы они не нужны.` : "";
  // Пропуск Google один на два шага (Search Console и GA4), считаем его один раз.
  const skippedSteps = new Set(steps.filter((s) => s.state === "skipped").map((s) => (s.id === "search_console" || s.id === "ga4" ? "google" : s.id))).size;
  return (
    <>
      <PageHead
        title={`Здравствуйте, ${me.user.display_name.split(" ")[0]}`}
        sub={`${left > 0 ? `Осталось шагов до запуска: ${left}. Пока данных о вашем сайте у нас нет, цифр на экране не будет.` : unknown > 0 ? `Шагов, которые мы точно знаем как невыполненные, нет. По ${unknown} шагам данных нет.` : "Все обязательные шаги запуска пройдены."}${optionalNote}${skippedSteps > 0 ? ` Пропущено: ${skippedSteps}, подключить можно позже.` : ""}`}
      />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <section className="card stack" aria-labelledby="steps-h">
        <div className="panel-title">
          <h2 id="steps-h">Запуск</h2>
        </div>
        <p className="small muted">
          Пройдено шагов: {steps.filter((s) => s.state === "done").length} из {steps.filter((s) => s.state !== "not_offered").length}. Подключено {sum.connected} из {sum.total}
          {sum.skipped ? `, пропущено: ${sum.skipped}` : ""}.
        </p>
        {next ? (
          <div className="list-item" style={{ cursor: "default" }} data-step={next.id}>
            <div className="grow">
              <div className="title">
                Следующий шаг: {next.title}
                {next.optional && (
                  <>
                    {" "}
                    <Badge plain>По желанию</Badge>
                  </>
                )}
              </div>
              <div className="small muted">{next.note}</div>
            </div>
            <div className="row" style={{ flexShrink: 0 }}>
              <Badge tone={STATE_LABEL[next.state].tone}>{STATE_LABEL[next.state].label}</Badge>
              {stepLinks[next.id] && (
                <Link className="btn sm" to={stepLinks[next.id]!}>
                  Открыть
                </Link>
              )}
            </div>
          </div>
        ) : (
          <p className="small muted">{unknown > 0 ? `По ${unknown} шагам данных нет.` : "Все шаги запуска пройдены или пропущены."}</p>
        )}
        {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
        <div className="row">
          <Link className="btn sm" to="/connect">
            Все шаги и подключения
          </Link>
        </div>
      </section>
      <FirstDiagnostics me={me} />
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
    </>
  );
}
