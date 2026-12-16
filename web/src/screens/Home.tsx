import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, type SetupStep } from "../setup";
import { type ConnState, connectionRows, type ServiceId, serviceViews, STATE_LABEL as CONN_LABEL, summarizeRows, useLoadable, useSkipped } from "../connections";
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
  // Состояние сервисов считает та же функция, что и экран «Подключения» (serviceViews + доступ WordPress и блог): на обоих экранах одни статусы и счетчик.
  const isWp = me.site?.engine === "wordpress";
  const wordpress = useLoadable(() => api.getWordPressAccess(), Boolean(me.site) && isWp);
  const blog = useLoadable(() => api.getBlog(), Boolean(me.site) && !isWp);
  const views = serviceViews(me, skipped, { wordpress: me.site && isWp ? wordpress : undefined, blog: me.site && !isWp ? blog : undefined });
  const sum = summarizeRows(connectionRows(me, views));
  const serviceOf = (id: SetupStep["id"]): ServiceId | null => (id === "search_console" || id === "ga4" ? "google" : id === "site" || id === "metrika" || id === "webmaster" || id === "access" ? id : null);
  const toStepState: Record<ConnState, SetupStep["state"]> = { connected: "done", skipped: "skipped", in_progress: "todo", not_connected: "todo", action_required: "attention", error: "attention", no_data: "unknown", loading: "unknown" };
  // Шаг, у которого есть строка на «Подключениях», берет оттуда состояние и подсказку; метка у карточки тоже оттуда (conn).
  const conn = new Map<SetupStep["id"], ConnState>();
  const steps = computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null, skipped }).map((st): SetupStep => {
    const view = views.find((v) => v.id === serviceOf(st.id));
    if (!view || st.state === "not_offered") return st;
    conn.set(st.id, view.state);
    return { ...st, state: toStepState[view.state], note: view.note || st.note };
  });
  const stepLinks = STEP_LINKS;
  // Ближайший шаг по порядку: 1) нужно действие (отозванный или сломанный доступ), обязательные раньше; 2) обязательные, где точно не сделано;
  // 3) обязательные без данных со ссылкой (бриф, если ответа нет; доступ к сайту всегда «нет данных»: кабинет не видит, выдан ли он, шаг не пропадает);
  // 4) по желанию, где не сделано. Данных нет (unknown) не считается невыполненным, но и не скрывается. Пока бриф грузится, шаг не показываем (ниже «Загружаем…»):
  // иначе вместо брифа мигнет необязательная Метрика.
  const briefLoading = brief.status === "loading";
  const has = (x: SetupStep, state: SetupStep["state"]) => x.state === state;
  const pick = (f: (x: SetupStep) => boolean) => steps.find(f);
  const next =
    pick((x) => !x.optional && has(x, "attention")) ??
    pick((x) => has(x, "attention")) ??
    pick((x) => !x.optional && has(x, "todo")) ??
    pick((x) => x.id === "brief" && has(x, "unknown")) ??
    pick((x) => !x.optional && has(x, "unknown") && Boolean(stepLinks[x.id])) ??
    pick((x) => Boolean(x.optional) && has(x, "todo")) ??
    null;
  const noData = steps.filter((x) => x.state === "unknown" && !(briefLoading && x.id === "brief")).map((x) => x.title);
  const waiting = articles.status === "ready" ? articles.data.filter((a) => a.status === "in_review").length : null;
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
        sub={`${left > 0 ? `Осталось шагов до запуска: ${left} (${required.filter((x) => x.state === "todo" || x.state === "attention").map((x) => x.title).join(", ")}). Пока данных о вашем сайте у нас нет, цифр на экране не будет.` : unknown > 0 ? `Шагов, которые мы точно знаем как невыполненные, нет. Шагов без данных: ${unknown}.` : "Все обязательные шаги запуска пройдены."}${optionalNote}${skippedSteps > 0 ? ` Пропущено: ${skippedSteps}, подключить можно позже.` : ""}`}
      />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <section className="card stack" aria-labelledby="steps-h">
        <div className="panel-title">
          <h2 id="steps-h">Запуск</h2>
        </div>
        <p className="small muted">
          {sum.title}.
        </p>
        {briefLoading ? (
          <p className="small muted">Загружаем…</p>
        ) : next ? (
          <div className="list-item" style={{ cursor: "default" }} data-step={next.id}>
            <div className="grow">
              <div className="title">
                Следующий шаг: {next.title}
                {" "}
                <Badge plain>{next.optional ? "По желанию" : "Обязательный"}</Badge>
              </div>
              <div className="small muted">{next.note}</div>
            </div>
            <div className="row" style={{ flexShrink: 0 }}>
              {conn.has(next.id) ? <Badge tone={CONN_LABEL[conn.get(next.id)!].tone}>{CONN_LABEL[conn.get(next.id)!].label}</Badge> : <Badge tone={STATE_LABEL[next.state].tone}>{STATE_LABEL[next.state].label}</Badge>}
              {stepLinks[next.id] && (
                <Link className="btn sm" to={stepLinks[next.id]!}>
                  Открыть
                </Link>
              )}
            </div>
          </div>
        ) : (
          <p className="small muted">{noData.length > 0 ? `Нет данных по шагам: ${noData.join(", ")}. Состояние видно на экране «Подключения».` : "Все шаги запуска пройдены или пропущены."}</p>
        )}
        {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
        <div className="row">
          <Link className="btn sm" to="/connect">
            Все подключения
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
