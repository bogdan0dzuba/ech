import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, type BlogLoad, type SetupStep } from "../setup";
import { connectionsSummary, publishKind, serviceViews, STATE_LABEL as CONN_LABEL, useSkipped } from "../connections";
import { type ArticlesLoad, headline, needFromYou, STEP_LINKS } from "../overview";
import { useLoadable } from "./Connections";
import { connectErrorText, githubConnectErrorText } from "../errors";
import { googleAvailable, googleConnectErrorText, googleOffers, googleVisible } from "../google";
import { githubReturnText, googleReturnText, markGithubChoose, pathWithReturn, returnProvider, takeReturn, wizardPath, yandexReturnNotice } from "../connectReturn";
import { Badge, Banner, PageHead, Skeleton, useAsync } from "../ui/kit";
import { isOwner } from "../roles";
import { launchMode, launchProgress, siteHost } from "../home";
import FirstDiagnostics from "./FirstDiagnostics";
import PackageBlock from "./home/PackageBlock";
import Results from "./home/Results";
import TopArticles from "./home/TopArticles";
import { AiBlock, PlanBlock } from "./home/PlanAndAi";

const STATE_LABEL: Record<SetupStep["state"], { label: string; tone?: "ok" | "warn" }> = {
  done: { label: "Готово", tone: "ok" },
  todo: { label: "Не сделано" },
  attention: { label: "Нужно действие", tone: "warn" },
  unknown: { label: "Нет данных" },
  skipped: { label: "Пропущено" },
  // Сервер этот сервис пока не предлагает: не «не сделано» и не «нет данных».
  not_offered: { label: "Пока недоступно" },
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
    const provider0 = params.get("provider");
    // Подключали с шага мастера: возвращаем на него, итог покажет сам мастер (Issue #577).
    // Шаг забираем один раз на адрес: эффект может сработать дважды (StrictMode), второй раз забирать было бы нечего.
    const key = params.toString();
    if (taken.current?.key !== key) {
      const provider = returnProvider(params);
      taken.current = { key, back: provider ? takeReturn(provider) : null };
    }
    // Выбор репозитория GitHub идет на шаге «Доступ» мастера: если шаг не запомнился, ведем на него сами.
    const back = taken.current.back ?? (params.get("connected") === "github" && params.get("choose") === "1" ? wizardPath("access", false) : null);
    if (back) {
      nav(pathWithReturn(back, params), { replace: true });
      return;
    }
    if (params.get("connected") === "1") setNotice(yandexReturnNotice(me, "home"));
    else if (params.get("connected") === "google") setNotice(googleReturnText(me, "home"));
    else if (params.get("connected") === "github") {
      setNotice(githubReturnText(params));
      if (params.get("choose") === "1") markGithubChoose();
    } else if (err) setNotice({ ok: false, text: (provider0 === "google" ? googleConnectErrorText(err, googleOffers(me)) : provider0 === "github" ? githubConnectErrorText(err) : connectErrorText(err)) ?? "" });
    else return;
    const rest = new URLSearchParams(params);
    rest.delete("connected");
    rest.delete("connect_error");
    rest.delete("provider");
    rest.delete("choose");
    setParams(rest, { replace: true });
  }, [params, setParams, me, nav]);
  const brief = useAsync(() => api.getBrief(), [api]);
  const articlesRaw = useAsync(() => api.listArticles(), [api]);
  const articles: ArticlesLoad = articlesRaw.status === "ready" ? { status: "ready", data: articlesRaw.data } : articlesRaw.status === "error" ? { status: "failed" } : { status: "loading" };
  const skipped = useSkipped(me.client.id);
  // Доступ WordPress и блог на поддомене загружаются так же, как на «Подключениях» (Issue #568): одни ответы, одни статусы на обоих экранах.
  // Раньше «Обзор» брал только /api/me и не знал, выдан ли доступ WordPress, поэтому писал «нет данных» там, где «Подключения» видели «не выдан».
  const kind = publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept);
  const wordpress = useLoadable(() => api.getWordPressAccess(), Boolean(me.site) && kind === "wordpress");
  const repo = useLoadable(() => api.getRepoAccess(), Boolean(me.site) && kind === "repo");
  const blogRaw = useLoadable(() => api.getBlog(), Boolean(me.site) && kind === "blog");
  const views = serviceViews(me, skipped, {
    wordpress: me.site && kind === "wordpress" ? wordpress : undefined,
    repo: me.site && kind === "repo" ? repo : undefined,
    blog: me.site && kind === "blog" ? blogRaw : undefined,
  });
  const blog: BlogLoad | undefined = me.site && kind === "blog" ? blogRaw : undefined;
  const briefLoading = brief.status === "loading";
  const steps = computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null, skipped, blog, wordpress: me.site && kind === "wordpress" ? wordpress : undefined, repo: me.site && kind === "repo" ? repo : undefined });
  // Метка шага, у которого есть строка на «Подключениях», берется из нее: «В процессе» там значит «В процессе» и здесь.
  // Google в «Подключениях» одна строка на два шага (Search Console и GA4), поэтому у них метки свои.
  const viewOf = (id: SetupStep["id"]) => (id === "site" || id === "metrika" || id === "webmaster" ? views.find((v) => v.id === id) : id === "access" ? views.find((v) => v.id === (kind !== "blog" || !me.site ? "access" : "blog")) : undefined);
  const badgeOf = (st: SetupStep) => {
    const v = viewOf(st.id);
    // Пропущенное шагом так и называется: у блога пропуск может стоять на старой пометке «access», которую строка «Блог» не читает.
    return v && st.state !== "not_offered" && st.state !== "skipped" ? CONN_LABEL[v.state] : STATE_LABEL[st.state];
  };
  const pending = briefLoading || (Boolean(me.site) && ((kind === "wordpress" ? wordpress : kind === "repo" ? repo : blogRaw).status === "loading"));
  const need = needFromYou(steps, articles, pending);
  const sum = connectionsSummary(me, views);
  const mode = launchMode(steps, pending);
  const progress = launchProgress(steps);
  const head = headline(steps, articles, pending);
  const host = siteHost(me.site?.url);
  const support = Boolean(me.support);
  // Google в числах Главной: экран Google есть и Search Console предлагается или уже выдана (иначе тупик «подключите» без кнопки).
  // Режим поддержки чисел Google не видит (решение 110): адреса google_* не запрашиваем вовсе.
  const googleOn = googleVisible(me) && googleAvailable(me).gsc && !support;
  const summaryLine = (
    <p className="small muted" data-testid="conn-summary">
      Подключения: {sum.title.charAt(0).toLowerCase() + sum.title.slice(1)}.
    </p>
  );
  return (
    <>
      <PageHead
        title={`Здравствуйте, ${me.user.display_name.split(" ")[0]}`}
        sub={
          mode === "line" && host ? (
            <>
              <span>Сайт {host}.</span> <span>{head}</span>
            </>
          ) : (
            head
          )
        }
      />
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <div className="stack-lg home">
        {need && need !== "loading" && (
          <section className="card stack" aria-labelledby="need-h" data-need={need.kind}>
            <div className="panel-title">
              <h2 id="need-h">Нужно от вас</h2>
            </div>
            <div className="list-item" style={{ cursor: "default" }}>
              <div className="grow">
                <div className="title">
                  {need.title}
                  {need.kind === "step" && (
                    <>
                      {" "}
                      <Badge plain>{need.required ? "Обязательно" : "По желанию"}</Badge>
                    </>
                  )}
                </div>
                <div className="small muted">{need.note}</div>
              </div>
              <div className="row" style={{ flexShrink: 0 }}>
                <Link className="btn" to={need.link}>
                  {need.linkText}
                </Link>
              </div>
            </div>
          </section>
        )}
        {mode === "card" ? (
          <>
            <section className="card stack" aria-labelledby="steps-h" data-launch="card" data-pending={String(pending)}>
              <div className="panel-title" style={{ marginBottom: 0 }}>
                <h2 id="steps-h">Запуск</h2>
                <span className="small muted" data-testid="launch-progress">
                  выполнено {progress.done} из {progress.total}
                </span>
              </div>
              {summaryLine}
              <ol className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
                {/* только то, что осталось сделать: готовые шаги не повторяют экран «Подключения» (решение 134), обязательные первыми;
                    шаг, ответ о котором еще идет, не мелькает «Нет данных» */}
                {[...steps.filter((s) => !s.optional), ...steps.filter((s) => s.optional)].filter((s) => s.state !== "done" && !(pending && s.state === "unknown")).map((s) => {
                  const label = badgeOf(s);
                  const link = STEP_LINKS[s.id];
                  return (
                    <li key={s.id} className="list-item" style={{ cursor: "default" }} data-step={s.id}>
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
              {needsYandexHint(me) && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
              <div className="row">
                <Link className="btn sm" to="/connect">
                  Все подключения
                </Link>
              </div>
            </section>
            <FirstDiagnostics me={me} />
          </>
        ) : (
          // Обязательные шаги пройдены (или ответы еще идут): вместо большой карточки одна строка; шаги по желанию ее не держат.
          <div className="row-between home-conn" data-launch={mode} data-pending={String(pending)}>
            {mode === "loading" ? <Skeleton h={14} w="40%" /> : summaryLine}
            <Link className="small" to="/connect">
              Все подключения
            </Link>
          </div>
        )}
        <PackageBlock articles={articles} />
        <Results google={googleOn} site={Boolean(me.site)} />
        <TopArticles articles={articles} support={support} google={googleOn} />
        <div className="home-pair">
          <PlanBlock owner={isOwner(me)} />
          <AiBlock support={support} />
        </div>
      </div>
    </>
  );
}
