import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { ArticleSummary, MetricPeriod } from "../api/types";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { useMe, useSiteOff } from "../auth/session";
import { briefFilled } from "../brief-fields";
import { applyPublishConnection, computeSteps, EMAIL_USER_YANDEX_HINT, needsYandexHint, readiness, type BlogLoad, type Readiness, type SetupStep } from "../setup";
import { badgeOf as connBadge, connectionsSummary, publishKind, serviceViews, useSkipped } from "../connections";
import { setupLeads, setupMatters } from "../setupLead";
import { useNextStep } from "./nextStep";
import { type ArticlesLoad, headline, calmText, needFromNext, needFromYou, needReview, publishNotes, PUBLISHING_SETUP_NOTE, STEP_LINKS } from "../overview";
import { useLoadable } from "./Connections";
import { connectErrorText, githubConnectErrorText } from "../errors";
import { google as googleConn, googleActive, googleAvailable, googleConnectErrorText, googleOffers, googleVisible } from "../google";
import { githubReturnText, googleReturnText, markGithubChoose, pathWithReturn, returnProvider, takeReturn, wizardPath, yandexReturnNotice } from "../connectReturn";
import { Badge, Banner, fmtDate, PageHead, Skeleton, useAsync } from "../ui/kit";
import { needsDecision } from "../ui/status";
import { decides, isOwner, isSeat, isTeam, readOnly, GOOGLE_HIDDEN_SUPPORT } from "../roles";
import { launchMode, numbersWait, PERIOD_LABEL, planSummary, siteHost, spanText, yandexState } from "../home";
import { decodeHost } from "../domain";
import AnalysisSteps from "./AnalysisSteps";
import FirstDiagnostics, { midSentence, siteGaveUp } from "./FirstDiagnostics";
import { EmailNudge } from "./EmailNudge";
import { MailQuestion } from "./MailQuestion";
import { BlockError, useBlock } from "./home/block";
import { firstArticleDay, nextFact, stopReason } from "./home/packageNowModel";
import { AiBlock, PlanBlock } from "./home/PlanAndAi";
import { PromotionHome, promotionHold } from "./home/PromotionHome";
import { PackageNow } from "./home/PackageNow";
import { SiteLinks } from "./home/SiteLinks";
import { SiteNow } from "./home/SiteNow";
import { FreshNow } from "./FreshNow";
import { TopOfPeriod, WorkAndResults } from "./home/Summary";
import { Done, History, Next } from "./home/WorkLog";
import { Hint, Section } from "../ui/Hint";
import { Segmented } from "../ui/Segmented";
import { periodRange } from "./analyticsModel";
import { V10Period, type HomeRange } from "./home/V10Period";
import { V10Health } from "./home/V10Health";
import { V10Metrics, type FirstAnswer, type SourceDates } from "./home/V10Metrics";
import "../styles/home.css";
import "../styles/v10-home.css";
import { withContact } from "../ui/contact";

const PERIODS: MetricPeriod[] = ["28", "90", "start"];

const publicationDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit",
});

function recentPublications(articles: ArticleSummary[]) {
  return articles.filter((a) => a.status === "published").map((article) => {
    const time = article.publish_at ? Date.parse(article.publish_at) : NaN;
    return { article, time: Number.isFinite(time) ? time : null };
  }).sort((a, b) => {
    if (a.time === null) return b.time === null ? 0 : 1;
    if (b.time === null) return -1;
    return b.time - a.time;
  }).slice(0, 3);
}

const STATE_LABEL: Record<SetupStep["state"], { label: string; tone?: "ok" | "warn" }> = {
  done: { label: "Готово", tone: "ok" },
  todo: { label: "Не сделано" },
  attention: { label: "Нужно действие", tone: "warn" },
  unknown: { label: "Нет данных" },
  skipped: { label: "Пропущено" },
  // Сервер этот сервис пока не предлагает: не «не сделано» и не «нет данных».
  not_offered: { label: "Пока недоступно" },
};

/** Две готовности на Главной (решение 926): аналитика и статьи отдельно, одна не ждет другую. */
const READY_LABEL: Record<Readiness["state"], { label: string; tone?: "ok" | "warn" | "accent" }> = {
  ready: { label: "Готова", tone: "ok" },
  partial: { label: "Частично", tone: "accent" },
  todo: { label: "Не готова" },
  attention: { label: "Нужно действие", tone: "warn" },
  unknown: { label: "Нет данных" },
  skipped: { label: "Пропущено" },
  waiting_us: { label: "Настраиваем мы", tone: "accent" },
  waiting_helper: { label: "Ждем помощника", tone: "accent" },
  manual: { label: "Ставите сами" },
};

/** Имя из почты (часть адреса до @) это не имя человека: здороваемся без него (Issue #579). */
export function greeting(u: { display_name: string; email?: string | null }) {
  const name = u.display_name.trim();
  return !name || name.toLowerCase() === u.email?.split("@")[0].toLowerCase() ? "Здравствуйте" : `Здравствуйте, ${name.split(" ")[0]}`;
}

/** К чему относится шаг в «Нужно от вас»; шаги по желанию так и называются. */
function needBadge(track: string | undefined, required: boolean | undefined): string {
  if (track === "analytics") return "Для аналитики";
  if (track === "articles") return "Для статей";
  return required ? "Обязательно" : "По желанию";
}

function ReadinessRows({ steps, pending }: { steps: SetupStep[]; pending: boolean }) {
  const r = readiness(steps);
  const rows: { id: string; title: string; v: Readiness }[] = [
    { id: "analytics", title: "Аналитика", v: r.analytics },
    // пока идет ответ о блоге или брифе, «нет данных» не мелькает
    { id: "articles", title: "Публикация статей", v: pending && r.articles.state === "unknown" ? { state: "unknown", text: "Проверяем…" } : r.articles },
  ];
  return (
    <ul className="list hm-ready" style={{ listStyle: "none", margin: 0, padding: 0 }} aria-label="Готовность">
      {rows.map(({ id, title, v }) => (
        <li key={id} className="row-between" data-ready={id} data-state={v.state}>
          <span className="small">
            <b>{title}:</b> <span className="muted">{v.text}</span>
          </span>
          <Badge tone={READY_LABEL[v.state].tone} plain={!READY_LABEL[v.state].tone}>
            {READY_LABEL[v.state].label}
          </Badge>
        </li>
      ))}
    </ul>
  );
}

/** «Обзор» v10: на первом экране числа и действия, остальное открывается по нажатию. */
function More({ wrap, children }: { wrap: boolean; children: ReactNode }) {
  if (!wrap) return <>{children}</>;
  return (
    <details className="v10-more" data-testid="home-more">
      <summary>Ход работы и пакет</summary>
      <div className="stack-lg">{children}</div>
    </details>
  );
}

export default function Home() {
  const me = useMe();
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
  // Возврат с подключения обрабатываем для всех проектов. В ожидании и на паузе не запрашиваем обычный список задач.
  const hold = promotionHold(me);
  if (hold) return (
    <>
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <PromotionHome key={me.client.id} state={hold} name={decodeHost(siteHost(me.site?.url) ?? "") || me.client.name} />
    </>
  );
  return <ActiveHome notice={notice} />;
}

function ActiveHome({ notice }: { notice: { ok: boolean; text: string } | null }) {
  const me = useMe();
  const api = useApi();
  const brief = useAsync(() => api.getBrief(), [api]);
  const articlesRaw = useAsync(() => api.listArticles(), [api]);
  const articles: ArticlesLoad = articlesRaw.status === "ready" ? { status: "ready", data: articlesRaw.data } : articlesRaw.status === "error" ? { status: "failed" } : { status: "loading" };
  const recent = articles.status === "ready" ? recentPublications(articles.data) : [];
  const skipped = useSkipped(me.client.id);
  // Доступ WordPress и блог на поддомене загружаются так же, как на «Подключениях» (Issue #568): одни ответы, одни статусы на обоих экранах.
  // Раньше «Обзор» брал только /api/me и не знал, выдан ли доступ WordPress, поэтому писал «нет данных» там, где «Подключения» видели «не выдан».
  const kind = publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept);
  const wordpress = useLoadable(() => api.getWordPressAccess(), Boolean(me.site) && kind === "wordpress");
  const repo = useLoadable(() => api.getRepoAccess(), Boolean(me.site) && kind === "repo");
  const blogRaw = useLoadable(() => api.getBlog(), Boolean(me.site) && kind === "blog");
  // Итог места публикации решает единый статус сервера, как на экране «Подключение блога» (приемка PR 926, С1).
  const pc = useLoadable(() => api.getPublishConnection(), Boolean(me.site));
  // Метрику и Вебмастер может вести «Настройка сайта»: тогда просим ее шаг, а не выбор счетчика (Issue #1206).
  const setupOn = setupMatters(me);
  // Чисел еще не было: ход настройки говорит, стоит ли на сайте счетчик (Issue #1206)
  const [blank, setBlank] = useState<{ first: FirstAnswer } | null>(null);
  const yandexOn = yandexState(me) === "on";
  const setupRaw = useLoadable(() => api.getSiteSetup(), setupOn || (blank !== null && yandexOn));
  const setup = setupOn ? setupRaw : undefined;
  const next = useNextStep(me);
  const views = serviceViews(me, skipped, {
    wordpress: me.site && kind === "wordpress" ? wordpress : undefined,
    repo: me.site && kind === "repo" ? repo : undefined,
    blog: me.site && kind === "blog" ? blogRaw : undefined,
    setup,
  });
  const blog: BlogLoad | undefined = me.site && kind === "blog" ? blogRaw : undefined;
  const briefLoading = brief.status === "loading";
  const steps = applyPublishConnection(
    computeSteps(me, { briefFilled: brief.status === "ready" ? briefFilled(brief.data.data) : null, skipped, blog, wordpress: me.site && kind === "wordpress" ? wordpress : undefined, repo: me.site && kind === "repo" ? repo : undefined, leads: setupLeads(me, setup) }),
    // пока идет свой ответ шага, статус сервера не применяем: шаг не мигает «не сделано» до ответа (Issue #568)
    me.site && (kind === "wordpress" ? wordpress : kind === "repo" ? repo : blogRaw).status !== "loading" ? pc : undefined,
  );
  // Метка шага, у которого есть строка на «Подключениях», берется из нее: «В процессе» там значит «В процессе» и здесь.
  // Google в «Подключениях» одна строка на два шага (Search Console и GA4), поэтому у них метки свои.
  const viewOf = (id: SetupStep["id"]) => (id === "site" || id === "metrika" || id === "webmaster" ? views.find((v) => v.id === id) : id === "access" ? views.find((v) => v.id === (kind !== "blog" || !me.site ? "access" : "blog")) : undefined);
  const badgeOf = (st: SetupStep) => {
    const v = viewOf(st.id);
    // Пропущенное шагом так и называется: у блога пропуск может стоять на старой пометке «access», которую строка «Блог» не читает.
    // Место публикации по статусу сервера: метка из него, а не из строки «Подключений» (приемка PR 926, С1).
    if (st.id === "access" && pc.status === "ready") {
      if (st.waitingUs) return { label: "Настраиваем мы" };
      if (st.helper) return { label: "Ждем помощника" };
      if (st.manual) return { label: "Ставите сами" };
      if (st.state === "attention") return STATE_LABEL.attention;
    }
    return v && st.state !== "not_offered" && st.state !== "skipped" ? connBadge(v) : STATE_LABEL[st.state];
  };
  const pending = briefLoading || setup?.status === "loading" || (Boolean(me.site) && ((kind === "wordpress" ? wordpress : kind === "repo" ? repo : blogRaw).status === "loading" || pc.status === "loading"));
  const owner = isOwner(me) && !me.support;
  const canDecide = decides(me);
  const seat = isSeat(me); // кабинет ведет сотрудник: от клиента нужно только согласие
  const firstSite = !me.site && owner;
  // Сотруднику дело называет сервер, то же, что в «Моих сайтах» и в «Подключениях»; клиенту и при сбое решает экран.
  const fromNext = needFromNext(next);
  const suggested = seat ? needReview(articles) : fromNext === undefined ? needFromYou(steps, articles, pending, canDecide, me.site?.url) : fromNext;
  // Адрес уже запрашиваем отдельной кнопкой в начале обзора.
  const need = firstSite && suggested && suggested !== "loading" && (suggested.stepId === "site" || suggested.code === "add_site") ? null : suggested;
  const sum = connectionsSummary(me, views);
  const mode = seat ? "line" : launchMode(steps, pending);
  // Сайт отключен: работа стоит, просить нечего. О паузе и «Включить сайт» говорит плашка на всех экранах (№1206, замечание 41)
  const off = useSiteOff();
  const head = off ? "" : seat ? "Подключения и настройку ведет ваш менеджер Echo AI." : headline(steps, articles, pending);
  const host = decodeHost(siteHost(me.site?.url) ?? "") || null;
  const support = Boolean(me.support);
  // Google в числах Главной: экран Google есть и Search Console предлагается или уже выдана (иначе тупик «подключите» без кнопки).
  // Режим поддержки чисел Google не видит (решение 110): адреса google_* не запрашиваем вовсе.
  const googleOn = googleVisible(me) && googleAvailable(me).gsc && !readOnly(me);
  // Плитки Google в сводке только у подключенного Google: Google по желанию (решение 110), а «не подключен» в трех рядах
  // повторял бы шаг запуска (аудит #865). Без подключения о нем говорят карточка запуска и «Подключения».
  const googleNums = googleOn && googleActive(googleConn(me));
  // «Сейчас на сайте» (решение 937): строки Google по тому же правилу, что в «Аналитике» (поддержке не показываются)
  const freshGoogle = !googleVisible(me) || readOnly(me) ? { gsc: false, ga4: false } : { gsc: googleAvailable(me).gsc, ga4: googleAvailable(me).ga4 && Boolean(me.site?.ga4_property_id) };
  // Один период на экран (Issue 865): сводка, весь сайт и выводы считаются за одни и те же 28, 90 дней или с начала работы.
  const [period, setPeriod] = useState<MetricPeriod>("28");
  const [metricRange, setMetricRange] = useState<HomeRange>({ choice: "28", period: "28", range: null });
  const [sourceDates, setSourceDates] = useState<SourceDates | null>(null);
  const [noNumbers, setNoNumbers] = useState(false);
  const onEmpty = useCallback((empty: boolean, none: boolean, first: FirstAnswer) => {
    setNoNumbers(empty);
    setBlank((b) => (none ? (b?.first === first ? b : { first }) : null));
  }, []);
  const wait = !me.site || !blank ? null
    : blank.first ? (blank.first === "google" ? "collect" : "collecting")
    : yandexOn && setupRaw.status === "loading" ? "loading"
      : numbersWait(me, setupRaw.status === "ready" ? setupRaw.data : null);
  // Счетчика на сайте нет: свежих чисел тоже нет, пустой блок не показываем. Настройка остановилась по сроку: код могли поставить без нее
  const codeLater = setupRaw.status === "ready" && setupRaw.data?.status === "expired";
  const freshShown = wait !== "loading" && wait !== "yandex" && wait !== "setup" && wait !== "choose" && (wait !== "counter" || codeLater);
  const rangeKey = `${metricRange.period}:${metricRange.range ? `${metricRange.range.from}/${metricRange.range.to}` : ""}`;
  const dates = sourceDates?.key === rangeKey ? sourceDates : null;
  const changeMetricRange = (v: HomeRange) => {
    setMetricRange(v);
    if (v.choice === "28" || v.choice === "90" || v.choice === "start") setPeriod(v.choice);
  };
  const results = useBlock(() => api.getHomeResults(period), [api, period], Boolean(me.site));
  const insightRangeKey = metricRange.range ? `${metricRange.range.from}/${metricRange.range.to}` : "";
  const insights = useBlock(() => metricRange.range
    ? api.getInsights(metricRange.period, metricRange.range)
    : api.getInsights(metricRange.period), [api, metricRange.period, insightRangeKey], Boolean(me.site));
  const res = results.status === "ready" ? results.data : results.status === "loading" ? results.data : undefined;
  // «Нужно от вас» одним блоком (аудит #865: одно и то же не повторяется в трех местах): шаг запуска или статьи (need),
  // цели-заявки из блока выводов (решение 871, DO-2; переподключение DO-1 уже есть в шагах), правки, ждущие согласия.
  const extra: { key: string; title: string; note: string; link: string; linkText: string }[] = [];
  if (insights.status === "ready" && !seat) {
    for (const a of insights.data.actions.filter((x) => x.kind === "client" && x.code === "lead_goals").slice(0, 1)) {
      extra.push({ key: a.code, title: "Отметьте цели-заявки", note: a.text, link: a.link ?? "/settings#lead-goals", linkText: a.link_text ?? "Открыть" });
    }
  }
  // Пока сервер повторяет проверку сам, человека не беспокоим; повторы кончились: открыть сайт и запустить проверку может только он (№1206, замечание 33)
  const siteRun = useBlock(() => api.getSitePlan(), [api], Boolean(me.site) && owner);
  const gaveUp = siteRun.status === "ready" ? siteGaveUp(siteRun.data) : null;
  if (gaveUp !== null && need !== "loading" && need?.link !== "/plan") extra.push({ key: "site_check", title: "Проверить сайт не удалось", note: `Причина: ${midSentence(gaveUp).replace(/[.!?]$/, "")}. Убедитесь, что сайт открывается, и запустите проверку заново.`, link: "/plan", linkText: "К проверке сайта" });
  if (owner && res && res.planned.edits_waiting > 0) {
    const n = res.planned.edits_waiting;
    extra.push({ key: "edits", title: `Правки статей ждут вашего согласия: ${n}`, note: "Посмотрите, что изменится на сайте, и согласуйте или отклоните.", link: "/edit", linkText: "Открыть правки" });
  }
  // Сервер сначала просит доступы: готовая статья, которая из-за площадки не выйдет, остается отдельной строкой.
  // То же, когда клиенту первым делом названы пропавшие числа (Issue #903): стоящая статья не теряется.
  const stuck = !seat && me.site && need !== "loading" && (fromNext !== undefined ? !["publish_action_required", "publish_error"].includes(need?.code ?? "") : need?.kind === "step" && (need.stepId === "metrika" || need.stepId === "webmaster")) ? needFromYou([], articles, false, canDecide, me.site?.url) : null;
  if (stuck && stuck !== "loading" && stuck.kind === "blocked") extra.push({ key: "blocked", title: stuck.title, note: stuck.note, link: stuck.link, linkText: stuck.linkText });
  // Статьи на согласовании не прячутся в раскрытии: если первым действием стоит другое, они идут отдельной строкой.
  const inReview = articles.status === "ready" ? articles.data.filter(needsDecision).length : 0;
  if (canDecide && inReview > 0 && need !== "loading" && need?.kind !== "review" && need?.code !== "review_articles") {
    extra.push({ key: "review", title: `Статьи ждут вашего решения: ${inReview}`, note: "Прочитайте и утвердите или отправьте на правки.", link: "/articles", linkText: "Открыть статьи" });
  }
  // План тем без согласования не дает писать статьи: когда согласует клиент (не система, решение 1267), это его действие и оно не прячется в раскрытии.
  const strategy = useBlock(() => api.getStrategy(), [api], Boolean(me.site) && !support);
  const planSaid = need !== "loading" && need?.code === "approve_plan";
  const plan = strategy.status === "ready" ? planSummary(strategy.data) : null;
  const unapproved = strategy.status === "ready" && strategy.data.auto_approve !== true && strategy.data.strategy && !strategy.data.strategy.approved;
  if (owner && unapproved && !planSaid) {
    // устаревший план согласовать нельзя, даже если тем на месяц в нем нет: сначала владелец собирает его заново
    if (strategy.data.stale.length > 0) extra.push({ key: "plan", title: "План тем нужно собрать заново", note: "После сборки изменились данные. Соберите план заново: пока он не согласован, статьи по нему не пишутся.", link: "/strategy", linkText: "Открыть план" });
    else if (plan?.kind === "ok" && plan.topics > 0) extra.push({ key: "plan", title: "План тем ждет вашего согласования", note: "Пока план не согласован, статьи по нему не пишутся.", link: "/strategy", linkText: "Согласовать план" });
  }
  // Остановка выпуска и ожидание на нашей стороне не прячутся в раскрытии.
  const pub = useBlock(() => api.getPublishing(), [api], Boolean(me.site) && !support);
  const auto = useBlock(() => api.getAutoAccept(), [api], Boolean(me.site) && !support);
  const stop = stopReason({ siteOff: false, paused: pub.status === "ready" ? pub.data.paused : undefined, connection: pc.status === "ready" ? { state: pc.data.state, publisher: pc.data.publisher } : undefined, reasons: undefined });
  const stopNote = stop && ["publishing_paused", "publishing_paused_client", "publisher_hold", "publisher_off"].includes(stop) ? nextFact(null, "", stop).note : null;
  const notes = seat || pending || articles.status === "loading" ? [] : publishNotes(steps, articles);
  const needResolved = need !== "loading" && results.status !== "loading" && insights.status !== "loading" && !(owner && me.site && (strategy.status === "loading" || siteRun.status === "loading"));
  // выводы или сводка не ответили: нужно ли что-то от клиента, неизвестно (нет данных), «ничего не нужно» не пишем
  const needFailed = needResolved && (insights.status === "error" || results.status === "error" || (owner && strategy.status === "error") || siteRun.status === "error");
  const needCount = needResolved && !needFailed ? (need ? 1 : 0) + extra.length : null;
  // Что будет дальше, пока не вышла ни одна статья: день из очереди или согласованного плана, только когда от клиента
  // ничего не нужно и выпуск не стоит. Причины остановки и выключенное автопринятие плана в очереди не видно: берем их
  // у «Статей»; без ответа даты нет.
  const firstDay = needCount === 0 && !off && !notes.length && articles.status === "ready" && recent.length === 0 && inReview === 0 && pub.status === "ready" && pc.status === "ready" && auto.status === "ready" && auto.data.enabled && !auto.data.stopped
    ? firstArticleDay(res?.planned ?? null, strategy.status === "ready" ? strategy.data : null, res?.today ?? "", stop)
    : null;
  const summaryLine = (
    <p className="small muted" data-testid="conn-summary">
      Подключения: {sum.title.charAt(0).toLowerCase() + sum.title.slice(1)}.
    </p>
  );
  // Карточка запуска: без сайта она первая (чисел еще нет), с сайтом идет после результатов: результат виден сразу,
  // а первый обязательный шаг и так стоит в «Нужно от вас» (пункт 7 поручения 18.12: на телефоне результаты высоко).
  const launchCard = mode === "card" ? (
    <>
      <section className="sec stack" aria-labelledby="steps-h" data-launch="card" data-pending={String(pending)}>
        <h2 id="steps-h">Запуск</h2>
        {summaryLine}
        {me.site && <ReadinessRows steps={steps} pending={pending} />}
        <ol className="list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {/* только то, что осталось сделать: готовые шаги не повторяют экран «Подключения» (решение 134), обязательные первыми;
              шаг, ответ о котором еще идет, не мелькает «Нет данных» */}
          {[...steps.filter((s) => !s.optional), ...steps.filter((s) => s.optional)].filter((s) => s.state !== "done" && !(pending && s.state === "unknown")).map((s) => {
            const label = badgeOf(s);
            const link = s.lead?.to ?? STEP_LINKS[s.id];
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
                      {s.lead?.label ?? "Открыть"}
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
  ) : null;

  const v10 = Boolean(me.site) && !off;
  const month = res?.planned.month;
  const freshNow = (
    <Section title="Сейчас на сайте" aside={<Link className="small" to="/analytics">Числа для анализа в «Аналитике»</Link>}>
      <FreshNow google={freshGoogle} />
    </Section>
  );
  return (
    <>
      {v10 ? <header className="v10-home-head" data-testid="v10-home-head">
        <div><h1>{host || me.client.name}</h1><p className="small muted">
          {dates?.goals && dates.search && dates.goals.from === dates.search.from && dates.goals.to === dates.search.to
            ? periodRange(dates.goals, fmtDate)
            : dates?.goals || dates?.search
              ? [dates.goals ? `Метрика: ${periodRange(dates.goals, fmtDate)}` : "", dates.search ? `Вебмастер: ${periodRange(dates.search, fmtDate)}` : ""].filter(Boolean).join(" · ")
              : metricRange.range ? periodRange(metricRange.range, fmtDate) : PERIOD_LABEL[period]}
        </p></div>
        <V10Period value={metricRange} onChange={changeMetricRange} />
      </header> : <PageHead
        title={greeting(me.user)}
        sub={
          (off || mode === "line") && host ? (
            <>
              <span>Сайт {host}.</span> <span>{head}</span>
            </>
          ) : (
            head
          )
        }
      />}
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <EmailNudge />
      <div className={`stack-lg home${v10 ? " v10-home" : ""}`}>
        <MailQuestion />
        {firstSite && (
          <section className="card stack" aria-label="Подключение сайта">
            <h2>Подключите сайт</h2>
            <p className="small muted" style={{ margin: 0 }}>Введите адрес, чтобы начать настройку.</p>
            <div><Link className="btn primary" to="/connect?step=site&guided=1">Подключить сайт</Link></div>
          </section>
        )}
        {!off && ((need && need !== "loading") || extra.length > 0) && (
          <section className="sec stack hm-need" aria-labelledby="need-h" data-need={need && need !== "loading" ? need.kind : extra[0].key}>
            <div className="panel-title">
              <h2 id="need-h">Нужно от вас</h2>
            </div>
            {need && need !== "loading" && (
              <div className="list-item" style={{ cursor: "default" }}>
                <div className="grow">
                  <div className="title">
                    {need.title}
                    {need.kind === "step" && (
                      <>
                        {" "}
                        <Badge plain>{needBadge(need.track, need.required)}</Badge>
                      </>
                    )}
                  </div>
                  {need.note && <div className="small muted">{withContact(need.note)}</div>}
                </div>
                {need.link && (
                  <div className="row" style={{ flexShrink: 0 }}>
                    <Link className="btn" to={need.link}>
                      {need.linkText}
                    </Link>
                  </div>
                )}
              </div>
            )}
            {extra.map((x) => (
              <div key={x.key} className="list-item" style={{ cursor: "default" }} data-need-extra={x.key}>
                <div className="grow">
                  <div className="title">{x.title}</div>
                  <div className="small muted">{x.note}</div>
                </div>
                <div className="row" style={{ flexShrink: 0 }}>
                  <Link className="btn" to={x.link}>
                    {x.linkText}
                  </Link>
                </div>
              </div>
            ))}
          </section>
        )}
        {v10 && (stopNote || notes.length > 0) && (
          <Banner kind="warn"><span data-testid="home-publish-notes">Выпуск статей. {[stopNote, ...notes.filter((n) => !(n === PUBLISHING_SETUP_NOTE && (stop === "publisher_off" || stop === "publisher_hold")))].filter(Boolean).join(" ")}</span></Banner>
        )}
        {v10 && (results.status === "error" || insights.status === "error") && (
          <BlockError what="не удалось загрузить часть сводки" onRetry={() => { results.retry(); insights.retry(); }} />
        )}
        {v10 && pub.status === "error" && <BlockError what="не удалось проверить паузу выпуска" onRetry={pub.retry} />}
        {v10 && Boolean(me.site) && pc.status === "failed" && steps.find((s) => s.id === "access")?.state !== "skipped" && <BlockError what="не удалось проверить место публикации" onRetry={pc.retry} />}
        {v10 && owner && strategy.status === "error" && <BlockError what="не удалось проверить согласование плана" onRetry={strategy.retry} />}
        {v10 && support && googleVisible(me) && <p className="small muted" data-role="google-support">{GOOGLE_HIDDEN_SUPPORT}</p>}
        {v10 && <V10Metrics key={me.client.id} period={metricRange.period} range={metricRange.range} onDates={setSourceDates} onEmpty={onEmpty} wait={wait === "loading" ? null : wait} google={{ gsc: googleNums, ga4: freshGoogle.ga4 }} support={support} />}
        {v10 && insights.status === "ready" && (() => {
          const changes = insights.data.changes.filter((c) => c.trend === "up" || c.trend === "down").slice(0, 2);
          const checks = insights.data.actions.filter((a) => a.kind === "check" && isTeam(me)).slice(0, 1);
          if (!changes.length && !checks.length) return null;
          return <Section title="Что изменилось">
            <ul className="hm-list">
              {changes.map((c) => <li key={`${c.source}:${c.metric}`}>{c.text}</li>)}
              {checks.map((a) => <li key={a.code}>{a.text} {a.link && <Link to={a.link}>{a.link_text ?? "Открыть"}</Link>}</li>)}
            </ul>
          </Section>;
        })()}
        {v10 && <div className="v10-secondary">
          <Section title="Статьи" aside={<Link className="small" to="/published">Все материалы</Link>}>
            {month && month.due !== null && month.published !== null && month.due > 0 && (
              <div className="v10-month" data-testid="home-month">
                <span className="small">В этом месяце вышло {month.published} из {month.due}</span>
                <span className="v10-month-bar" aria-hidden="true"><span style={{ width: `${Math.min(100, Math.round((month.published / month.due) * 100))}%` }} /></span>
              </div>
            )}
            {articles.status === "loading" ? <Skeleton h={14} w="60%" /> : articles.status === "failed" ? <p className="small muted">Не удалось загрузить статьи.</p> :
              recent.length ? (
                <ul className="hm-list">{recent.map(({ article: a, time }) => (
                  <li key={a.id}><span className="hm-list-day">{time === null ? "—" : publicationDay.format(time).replace("/", ".")}</span><Link to={`/articles/${encodeURIComponent(a.id)}`}>{a.title}</Link></li>
                ))}</ul>
              ) : firstDay ? <p className="small" data-testid="first-article">Первая статья выйдет {firstDay}, делать ничего не нужно.</p> : <p className="small muted">Опубликованных статей пока нет.</p>}
          </Section>
          <AiBlock support={support} />
          {isTeam(me) && <V10Health google={{ gsc: googleNums, ga4: freshGoogle.ga4 }} />}
        </div>}
        {v10 && <SiteLinks />}
        {/* «Работа по сайту» у команды лежит в меню аккаунта: аудит и план открываются и отсюда (Issue #137) */}
        {isTeam(me) && me.site && (
          <nav className="row" aria-label="Работа по сайту">
            <Link className="btn sm" to="/audit">Аудит сайта</Link>
            <Link className="btn sm" to="/plan">План оптимизации</Link>
          </nav>
        )}
        {v10 && noNumbers && freshShown && freshNow}
        <More wrap={v10}>
        {v10 && <p className="small muted" data-testid="home-launch-summary">{head}</p>}
        {!me.site && launchCard}
        {me.site ? (
          <>
            {!off && !(v10 && noNumbers) && freshNow}
            {v10 && (metricRange.choice === "7" || metricRange.choice === "custom") && <p className="small muted" data-testid="home-summary-period">Сводка работ ниже за отдельный период: {PERIOD_LABEL[period]}.</p>}
            <Section
              title="Работа и результаты"
              className="hm-main"
              aside={!v10 && <Segmented label="Период" value={period} options={PERIODS.map((p) => ({ id: p, label: PERIOD_LABEL[p] }))} onChange={setPeriod} size="sm" />}
            >
              <WorkAndResults q={results} google={googleNums} />
              {res && (
                <p className="hm-note">
                  {res.from && res.to ? `Работы: ${spanText(res.from, res.to)}. ` : ""}
                  Числа статей считаются только по адресам наших статей; рост остального сайта нам не приписывается.{" "}
                  <Hint>Поисковые сервисы отдают окончательные числа с задержкой в 3 дня, поэтому даты чисел у плиток результата свои. Метрика, Google и Яндекс считают по-разному и не складываются.</Hint>
                </p>
              )}
            </Section>
            {!v10 && <Section title="Весь сайт" aside={<Link className="small" to="/analytics">Подробно в «Аналитике»</Link>}>
              <SiteNow period={period} google={googleNums} insights={insights} />
            </Section>}
            {res && (
              <div className="hm-pair">
                <Done data={res} />
                <Next data={res} needCount={off ? null : needCount} needFailed={needFailed && !off} calm={calmText(next)} />
              </div>
            )}
            {res && (
              <div className="hm-pair">
                <History data={res} />
                <TopOfPeriod data={res} />
              </div>
            )}
            {/* ход анализа сайта и бизнеса (решение 958): идет без подключения блога */}
            {!off && <AnalysisSteps />}
            {!off && launchCard}
          </>
        ) : (
          <Section title="Работа и результаты">
            <p className="small muted" data-testid="results-no-site">
              {seat ? "Показатели появятся, когда ваш менеджер укажет сайт." : <>Укажите сайт, чтобы здесь появились показатели визитов и заявок при наличии данных. <Link to="/connect?step=site">Указать сайт</Link></>}
            </p>
          </Section>
        )}
        {/* за 10 секунд: за что платите, что вышло, что делаем, что ждет согласия, когда следующая публикация (приоритет 6, 18.12) */}
        <PackageNow
          results={res}
          resultsFailed={results.status === "error"}
          resultsLoading={results.status === "loading" && !res}
          waiting={articles.status === "ready" ? articles.data.filter(needsDecision).length : articles.status === "failed" ? null : "loading"}
          edits={!me.site || canDecide !== owner ? 0 : res && results.status !== "error" ? res.planned.edits_waiting : null}
          periodLabel={PERIOD_LABEL[period]}
          siteOff={Boolean(me.client.site_off)}
          connection={!me.site ? undefined : pc.status === "loading" ? "loading" : pc.status === "ready" ? { state: pc.data.state, publisher: pc.data.publisher } : null}
          support={support}
          canDecide={canDecide}
        />
        <div className="home-pair">
          <PlanBlock owner={isOwner(me)} />
          {!v10 && <AiBlock support={support} />}
        </div>
        {!off && mode !== "card" && (
          // Обязательные шаги пройдены (или ответы еще идут): вместо большой карточки одна строка внизу; шаги по желанию ее не держат.
          <div className="stack home-conn-wrap">
            {mode === "line" && me.site && <ReadinessRows steps={steps} pending={pending} />}
            <div className="row-between home-conn" data-launch={mode} data-pending={String(pending)}>
              {mode === "loading" ? <Skeleton h={14} w="40%" /> : summaryLine}
              <Link className="small" to="/connect">
                Все подключения
              </Link>
            </div>
          </div>
        )}
        </More>
      </div>
    </>
  );
}
