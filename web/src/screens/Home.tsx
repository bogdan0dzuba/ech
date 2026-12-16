import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, type BlogLoad, type SetupStep } from "../setup";
import { serviceViews, STATE_LABEL as CONN_LABEL, summary, useSkipped } from "../connections";
import { connectErrorText } from "../errors";
import { googleConnectErrorText, googleOffers } from "../google";
import { googleReturnText, pathWithReturn, returnProvider, takeReturn, yandexReturnNotice } from "../connectReturn";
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
  const nav = useNavigate();
  const taken = useRef<{ key: string; back: string | null } | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const err = params.get("connect_error");
    const fromGoogle = params.get("provider") === "google";
    // Подключали с шага мастера: возвращаем на него, итог покажет сам мастер (Issue #577).
    // Шаг забираем один раз на адрес: эффект может сработать дважды (StrictMode), второй раз забирать было бы нечего.
    const key = params.toString();
    if (taken.current?.key !== key) {
      const provider = returnProvider(params);
      taken.current = { key, back: provider ? takeReturn(provider) : null };
    }
    const back = taken.current.back;
    if (back) {
      nav(pathWithReturn(back, params), { replace: true });
      return;
    }
    if (params.get("connected") === "1") setNotice(yandexReturnNotice(me, "home"));
    else if (params.get("connected") === "google") setNotice(googleReturnText(me, "home"));
    else if (err) setNotice({ ok: false, text: (fromGoogle ? googleConnectErrorText(err, googleOffers(me)) : connectErrorText(err)) ?? "" });
    else return;
    const rest = new URLSearchParams(params);
    rest.delete("connected");
    rest.delete("connect_error");
    rest.delete("provider");
    setParams(rest, { replace: true });
  }, [params, setParams, me, nav]);
  const brief = useAsync(() => api.getBrief(), [api]);
  const articles = useAsync(() => api.listArticles(), [api]);
  // Нет ответа сервера по брифу (загрузка или сбой) = нет данных, а не «не заполнен».
  const skipped = useSkipped(me.client.id);
  // Сайт не на WordPress: способ публикации это блог на поддомене, его состояние нужно шагу «Доступ». Нет ответа = «нет данных».
  const blogNeeded = Boolean(me.site) && me.site?.engine !== "wordpress";
  const blogRaw = useAsync(async () => (blogNeeded ? await api.getBlog() : null), [api, blogNeeded]);
  const blog: BlogLoad | undefined = !blogNeeded ? undefined : blogRaw.status === "ready" && blogRaw.data ? { status: "ready", data: blogRaw.data } : blogRaw.status === "error" ? { status: "failed" } : { status: "loading" };
  const steps = computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null, skipped, blog });
  const stepLinks = STEP_LINKS;
  const waiting = articles.status === "ready" ? articles.data.filter((a) => a.status === "in_review").length : null;
  // Блок «Подключения» только из /api/me: доступ WordPress и блог требуют отдельных ответов, их состояние на экране «Подключения».
  const conn = serviceViews(me, skipped).filter((v) => v.id === "site" || v.id === "metrika" || v.id === "webmaster" || v.id === "google");
  const sum = summary(conn);
  // Подключения по желанию (Метрика, Вебмастер, Google) не условие начала работы: в «осталось до запуска» они не входят.
  const required = steps.filter((s) => !s.optional);
  const left = required.filter((s) => s.state === "todo" || s.state === "attention").length;
  const unknown = required.filter((s) => s.state === "unknown").length;
  const optionalOpen = steps.filter((s) => s.optional && (s.state === "todo" || s.state === "attention")).length;
  const optionalNote = optionalOpen > 0 ? ` Подключений по желанию осталось: ${optionalOpen}, для начала работы они не нужны.` : "";
  // Пропуск Google один на два шага (Search Console и GA4), считаем его один раз, как блок «Подключения» ниже.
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
                  {link && s.state !== "done" && s.state !== "not_offered" && (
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
      <section className="card stack" aria-labelledby="conn-h">
        <div className="panel-title">
          <h2 id="conn-h">Подключения</h2>
        </div>
        <p className="small muted">
          Подключайте в любом порядке: пропущенное можно подключить позже. Подключено {sum.connected} из {sum.total}
          {sum.skipped ? `, пропущено: ${sum.skipped}` : ""}.
        </p>
        {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
        <ul className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {conn.map((v) => {
            const l = CONN_LABEL[v.state];
            return (
              <li key={v.id} className="list-item" style={{ cursor: "default" }} data-service={v.id}>
                <div className="grow">
                  <div className="title">{v.title}</div>
                  {/* Проблемы и подсказки подробно на экране «Подключения»: здесь только факты, чтобы не повторять плашку «Подключить заново». */}
                  {(v.state === "connected" || v.state === "skipped" || v.state === "no_data") && <div className="small muted">{v.note}</div>}
                </div>
                <Badge tone={l.tone}>{l.label}</Badge>
              </li>
            );
          })}
        </ul>
        <div className="row">
          <Link className="btn" to="/connect">
            Все подключения
          </Link>
        </div>
      </section>
    </>
  );
}
