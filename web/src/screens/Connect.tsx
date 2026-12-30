import { HelpAsk } from "./HelpAsk";
import { resolveTopic } from "../help";
import { noteError, placeOf } from "../lastError";
import { SiteConnections } from "./SiteConnections";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ACCESS_INVITE_PATH } from "../accessLink";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { DiscoverResponse, Engine, Me, MetrikaCounter, SiteProbe, SourceResult, WebmasterHost, WebmasterStatus } from "../api/types";
import { siteOverviewPath, useMe, useSession } from "../auth/session";
import { checkSiteUrl } from "../domain/url";
import { beginConnect } from "../auth/login";
import { connectErrorText, errorText, githubConnectErrorText, sourceErrorText } from "../errors";
import { useSaved } from "../ui/useSaved";
import { expectedButHost, expectedSite, isSiteChanged } from "../expectedSite";
import { type CheckOutcome, WebmasterVerify } from "./WebmasterVerify";
import { engineFromProbe, hostOf, metrikaGuide, metrikaVerdict, type MetrikaVerdict, probeIsFor, webmasterGuide, webmasterVerdict, type WebmasterVerdict } from "../wizard";
import { isOwner, isSeat } from "../roles";
import { badgeOf, googleTrouble, metrikaLine, publishingLine, publishKind, serviceViews, setSkipped, useSkipped, webmasterLine, type Extras, type ServiceId } from "../connections";
import { BlogConnect } from "./BlogConnect";
import { Connections, useLoadable } from "./Connections";
import { QuickSite } from "./QuickSite";
import { ENGINE_LABEL, GUIDE, guideUrl } from "../guides";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, WEBMASTER_RIGHTS, webmasterReadRefused, webmasterRights, yandex } from "../setup";
import { LEAD_LOADING, type SetupLead, setupLeads, setupMatters, startLead } from "../setupLead";
import { SITE_SETUP_PATH } from "../siteSetup";
import { google, googleConnectErrorText, googleGrants, googleOffers, googleTitle, googleVisible, gscLabel, showsGa4 } from "../google";
import { githubReturnText, googleReturnText, markGithubChoose, returnProvider, RETURN_PARAMS, wizardPath, yandexReturnNotice } from "../connectReturn";
import { GoogleStep, useGoogleDiscover } from "./GoogleAccess";
import { CompanyStep } from "./CompanyProfile";
import { useCompanyOn } from "./companyProfile/useCompanyOn";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, sentence, toast } from "../ui/kit";
import { ASKED_NOTE, ASKED_TITLE, resourceKind, splitResources, type ResourceFlags } from "../resources";
import { OtherAccount, OthersToggle, ResourceNote, StaleChoice } from "./ResourceParts";
import { Found } from "./Found";
import { getDiscover, isYandexDiscover, putDiscover, withSelected } from "../discoverCache";
import { withContact } from "../ui/contact";
import { SeatPermissions } from "./SeatPermissions";

const ALL_STEPS = [
  { id: "site", title: "Сайт" },
  { id: "metrika", title: "Метрика" },
  { id: "webmaster", title: "Вебмастер" },
  { id: "google", title: "Google" },
  // «О компании» с автозаполнением (решение 935): только при включенном выключателе для клиента
  { id: "company", title: "О компании" },
  { id: "access", title: "Блог" },
  { id: "done", title: "Готово" },
] as const;
type StepId = (typeof ALL_STEPS)[number]["id"];
/** Шага «Google» нет, пока Google не настроен на сервере и не подключен: ни кнопки, ни «скоро». Шага «О компании» нет,
 * пока выключатель ECHO_COMPANY_PROFILE не включен для клиента: тогда анкета прежняя, в «Настройках». */
const stepsFor = (showGoogle: boolean, showCompany = false) =>
  ALL_STEPS.filter((s) => (s.id !== "google" || showGoogle) && (s.id !== "company" || showCompany));

const ENGINES: Engine[] = ["wordpress", "tilda", "bitrix", "static", "other", "unknown"];

type DiscoverState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "failed"; message: string }
  | { status: "ready"; data: DiscoverResponse; /** Новый поиск не пустили (429): показан прежний результат. */ staleNote: string | null };

/** Подсказка над прежним результатом, когда сервер просит подождать между поисками (Issue #576). */
const STALE_NOTE = "Показываем результат прошлого поиска. Новый можно запустить через 15 секунд.";

/**
 * Поиск счетчиков и сайтов на токене клиента. Запрашивается один раз на мастер, повтор по кнопке. Прежний ответ помнится во вкладке
 * (src/discoverCache.ts): моложе 15 секунд показываем без запроса, при 429 остается прежний список, а не сбой (Issue #576).
 * cacheKey: клиент, подключение, сайт; отметку «выбрано» пересчитываем по сайту проекта.
 */
function useDiscover(enabled: boolean, cacheKey: string, site: Me["site"]) {
  const api = useApi();
  const [state, setState] = useState<DiscoverState>({ status: "idle" });
  const started = useRef<string | null>(null);
  const keyRef = useRef(cacheKey);
  keyRef.current = cacheKey;
  const siteRef = useRef(site);
  siteRef.current = site;
  const seq = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const run = useCallback(
    (force: boolean, auto = false) => {
      if (timer.current) clearTimeout(timer.current);
      const mine = ++seq.current;
      const hit = getDiscover<DiscoverResponse>("yandex", keyRef.current, isYandexDiscover);
      if (!force && hit?.fresh) {
        setState({ status: "ready", data: withSelected(hit.data, siteRef.current), staleNote: null });
        return;
      }
      setState({ status: "loading" });
      api.discover().then(
        (data) => {
          if (mine !== seq.current) return;
          putDiscover("yandex", keyRef.current, data);
          setState({ status: "ready", data, staleNote: null });
        },
        (e) => {
          if (mine !== seq.current) return;
          const limited = e instanceof ApiRequestError && e.code === "rate_limited";
          const prev = limited ? getDiscover<DiscoverResponse>("yandex", keyRef.current, isYandexDiscover) : null;
          // Прежнего ответа для этого подключения нет (например, сразу после смены аккаунта, Issue #578: ключ кэша включает
          // обновление подключения, ресурсы прежнего аккаунта не показываем): один раз повторяем сами, когда пройдет срок.
          if (limited && !prev && !auto) {
            timer.current = setTimeout(() => {
              if (mine === seq.current) run(true, true);
            }, 16000);
            return;
          }
          setState(prev ? { status: "ready", data: withSelected(prev.data, siteRef.current), staleNote: STALE_NOTE } : { status: "failed", message: errorText(e) });
        },
      );
    },
    [api],
  );
  // Ключ сменился (другой сайт или аккаунт): прежний список, предвыбор и поздний ответ к новому не относятся, ищем заново.
  useEffect(() => {
    if (started.current === null || started.current === cacheKey) return;
    started.current = null;
    seq.current++;
    if (timer.current) clearTimeout(timer.current);
    setState({ status: "idle" });
  }, [cacheKey]);
  useEffect(() => {
    if (enabled && started.current === null) {
      started.current = cacheKey;
      run(false);
    }
  }, [enabled, cacheKey, run]);
  const retry = useCallback(() => run(true), [run]);
  return { state, retry };
}

/** Последняя проба сайта: с сервера при открытии мастера (не проверять сайт заново при каждом заходе). */
function useStoredProbe(site: Me["site"]) {
  const api = useApi();
  const [probe, setProbe] = useState<SiteProbe | null>(null);
  const asked = useRef<string | null>(null);
  const url = site?.url;
  useEffect(() => {
    // Адрес сменили (в другом окне): сохраненную проверку нового сайта спрашиваем заново (№1206)
    if (!url || asked.current === url) return;
    asked.current = url;
    api.getProbe().then(
      // поздний ответ не стирает проверку нынешнего адреса
      (p) => p && setProbe((now) => (probeIsFor(now, asked.current!) && !probeIsFor(p, asked.current!) ? now : p)),
      () => {
        /* нет сохраненной пробы: мастер работает без нее, «нет данных» */
      },
    );
  }, [api, url]);
  return [probe, setProbe] as const;
}

/** Полоса шагов помощника: любой шаг открывается по клику, порядок не обязателен (Issue #437). */
function Stepper({ current, done, trouble, skipped, steps, accessKey, onGo }: { current: StepId; done: Set<StepId>; trouble: ReadonlyMap<StepId, string>; skipped: ReadonlySet<ServiceId>; steps: readonly { id: StepId; title: string }[]; accessKey: ServiceId; onGo: (s: StepId) => void }) {
  const isSkipped = (id: StepId) => skipped.has((id === "access" ? accessKey : id) as ServiceId);
  return (
    <ol className="wiz-steps" aria-label="Шаги подключения">
      {steps.map((s) => (
        <li key={s.id} className={s.id === current ? "cur" : done.has(s.id) ? "done" : trouble.has(s.id) ? "warn" : isSkipped(s.id) ? "skip" : ""}>
          <button
            type="button"
            className="wiz-step-btn"
            onClick={() => onGo(s.id)}
            aria-current={s.id === current ? "step" : undefined}
            aria-label={`${s.title}${done.has(s.id) ? ", подключено" : trouble.has(s.id) ? `, ${trouble.get(s.id)}` : isSkipped(s.id) ? ", пропущено" : ""}`}
          >
            <span>{s.title}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

/** Шагу нужен сайт: объясняем и даем указать его на месте, экран не блокируем. */
function NeedSite({ title, id, onSkip, onBack, skippable }: { title: string; id: string; skippable: boolean; onSkip: () => void; onBack: () => void }) {
  return (
    <section className="card stack" aria-labelledby={id}>
      <h2 id={id}>
        {title}
      </h2>
      <QuickSite />
      <div className="row">
        {skippable && (
          <button className="btn ghost" onClick={onSkip}>
            Пропустить, подключу позже
          </button>
        )}
        <button className="btn ghost" onClick={onBack}>
          К подключениям
        </button>
      </div>
    </section>
  );
}

/**
 * Список счетчиков или сайтов с выбором (Issue #494): по умолчанию только подходящие к сайту клиента. Единственный подходящий
 * выбран заранее (клиент нажимает «Все верно»), остальное за ссылкой и не выбирается. Решение о привязке принимает сервер.
 */
function ResourceBlock<T extends ResourceFlags & { id: string }>({
  result,
  title,
  none,
  noFit,
  render,
  value,
  onPick,
  canPick,
  savedId,
  staleWhat,
  staleNone,
  replaceLabel,
}: {
  result: SourceResult<T>;
  title: string;
  /** Список на аккаунте пуст. */
  none: React.ReactNode;
  /** На аккаунте есть ресурсы, но ни один не подходит. */
  noFit: React.ReactNode;
  render: (x: T) => React.ReactNode;
  value: string | null;
  onPick: (id: string) => void;
  /** Дополнительное условие выбора (сайт Вебмастера подтвержден). */
  canPick?: (x: T) => boolean;
  /** Что уже сохранено в проекте. */
  savedId: string | null;
  staleWhat: (x: T) => React.ReactNode;
  staleNone: React.ReactNode;
  replaceLabel: (x: T) => React.ReactNode;
}) {
  if (result.status === "error") return <Banner kind="crit">{sourceErrorText(result.error)}</Banner>;
  if (result.status === "none") return <Banner kind="info">{none}</Banner>;
  const split = splitResources(result.items, (x) => x.id === savedId, canPick);
  return (
    <div className="stack">
      {split.stale.map((x) => (
        <StaleChoice key={x.id} what={staleWhat(x)} replacement={split.sole ? { label: replaceLabel(split.sole), onReplace: () => onPick(split.sole!.id) } : null} none={split.asked.length > 0 ? <>Ниже есть счетчик с посещениями вашего сайта.</> : staleNone} />
      ))}
      {split.list.length === 0 && split.asked.length === 0 ? (
        <Banner kind="info">{noFit}</Banner>
      ) : (
        <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="label" style={{ marginBottom: 8 }}>
            {title}
          </legend>
          {split.list.map((x) => {
            const pickable = split.pickable.includes(x);
            return (
              <label key={x.id}>
                <input type="radio" name={title} checked={value === x.id} disabled={!pickable} onChange={() => onPick(x.id)} />
                <span className="grow">
                  {render(x)}
                  <ResourceNote x={x} />
                </span>
              </label>
            );
          })}
          {split.asked.length > 0 && (
            <p className="small">
              <b>{ASKED_TITLE}.</b> {ASKED_NOTE}
            </p>
          )}
          {split.asked.map((x) => (
            <label key={x.id}>
              <input type="radio" name={title} checked={value === x.id} onChange={() => onPick(x.id)} />
              <span className="grow">{render(x)}</span>
            </label>
          ))}
        </fieldset>
      )}
      <OthersToggle items={split.hidden} idOf={(x) => x.id} render={render} />
    </div>
  );
}

/** Не владелец видит состояние, но не меняет: подключение и сайт настраивает владелец клиента. */
export default function Connect() {
  const me = useMe();
  // Сотруднику в кабинете, который он не ведет: те же строки, что в «Клиентах», а не выжимка для участника
  if (!isOwner(me) && me.platform_role !== "client" && !me.support) {
    const site = me.projects?.find((p) => p.id === me.client.id), boss = site?.lead ?? site?.owner_name;
    return (
      <>
        <PageHead title="Подключения" />
        <section className="card stack">
          <p className="small muted">Здесь только просмотр. {boss ? <>Подключать и менять сервисы можно только из аккаунта владельца сайта: <b>{boss}</b>.</> : "Подключает и меняет сервисы владелец сайта."}</p>
          <SiteConnections projectId={me.client.id} host={me.client.name} canAct={false} busy={false} onOpen={() => {}}
            shown={(key) => key !== "google" || googleVisible(me)} />
        </section>
      </>
    );
  }
  if (!isOwner(me)) {
    return (
      <>
        <PageHead title="Подключения" />
        <Banner kind="info">{isSeat(me) ? "Подключения ведет ваш менеджер Echo AI. От вас ничего настраивать не нужно." : <>Подключение Яндекса{googleVisible(me) ? ", Google" : ""} и сайта настраивает владелец вашего клиента. Вам доступны остальные разделы.</>}</Banner>
        <section className="card stack">
          <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
            <li>Сайт: {me.site ? me.site.url : "нет данных"}</li>
            <li>Метрика: {metrikaLine(me) ?? "не подключена"}</li>
            <li style={{ overflowWrap: "anywhere" }}>Вебмастер: {webmasterLine(me) ?? "не подключен"}</li>
            {googleVisible(me) && <GoogleLines me={me} />}
          </ul>
        </section>
        {isSeat(me) && me.site && <SeatPermissions wordpress={me.site.engine === "wordpress"} />}
      </>
    );
  }
  // Без ?step= открывается экран «Подключения»; мастер и отдельные шаги открываются по ?step= (Issue #437).
  return <ConnectRoute />;
}

function ConnectRoute() {
  const me = useMe();
  const [params, setParams] = useSearchParams();
  const step = params.get("step");
  // Возврат с согласия Яндекса или Google на этот экран (Issue #577): итог показываем плашкой и убираем параметры из адреса.
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const wizard = Boolean(step && ALL_STEPS.some((s) => s.id === step));
  useEffect(() => {
    const provider = returnProvider(params);
    if (!provider) return;
    const err = params.get("connect_error");
    if (err) noteError(err);
    const where = wizard ? "wizard" : "list";
    if (params.get("connected") === "1") setNotice(yandexReturnNotice(me, where));
    else if (params.get("connected") === "google") setNotice(googleReturnText(me, where));
    else if (params.get("connected") === "github") {
      setNotice(githubReturnText(params));
      if (params.get("choose") === "1") markGithubChoose();
    } else if (err) setNotice({ ok: false, text: (provider === "google" ? googleConnectErrorText(err, googleOffers(me)) : provider === "github" ? githubConnectErrorText(err) : connectErrorText(err)) ?? "" });
    const rest = new URLSearchParams(params);
    for (const k of RETURN_PARAMS) rest.delete(k);
    setParams(rest, { replace: true });
  }, [params, setParams, me, wizard]);
  if (wizard) return <ConnectWizard notice={notice} />;
  return (
    <>
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <Connections />
      <HelpAsk topic="connect" place="/connect" />
    </>
  );
}

/** Строки про Google в итогах: что выбрано, без догадок. Подключенность Google и выбор показываем раздельно по сервисам. */
function GoogleLines({ me }: { me: Me }) {
  const g = google(me);
  const on = g?.status === "connected";
  const site = me.site;
  // Выбор сервиса, право на который снято, не считаем подключенным (как в карточке «Подключений»).
  const { gsc, ga4 } = googleGrants(g);
  // Доступ сломан: выбранный сайт или ресурс данных не дает, поэтому говорим то же, что карточка «Подключений» (№1206)
  const broken = googleTrouble(me);
  if (broken) return <li>Google: {broken}</li>;
  const gscNote = site?.gsc_site_url && gsc === false ? `сайт ${gscLabel(site.gsc_site_url).title} выбран, но доступ не выдан` : site?.gsc_site_url ? `сайт ${gscLabel(site.gsc_site_url).title}` : "сайт не выбран";
  const ga4Note = site?.ga4_property_id && ga4 === false ? `ресурс №${site.ga4_property_id} выбран, но доступ не выдан` : site?.ga4_property_id ? `ресурс №${site.ga4_property_id}` : "не подключен (только если счетчик уже стоит на сайте)";
  return (
    <>
      <li>Search Console: {on ? gscNote : "не подключен"}</li>
      {showsGa4(me) && <li>GA4: {on ? ga4Note : "не подключен"}</li>}
    </>
  );
}

function ConnectWizard({ notice }: { notice: { ok: boolean; text: string } | null }) {
  const api = useApi();
  const me = useMe();
  const { refresh, refreshQuiet } = useSession();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const showGoogle = googleVisible(me);
  // Пометка пропуска шага «Блог»: blog у сайта без доступа в сайт, access у WordPress и репозитория (Issue #567).
  const otherEngine = Boolean(me.site) && publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept) === "blog";
  const company = useCompanyOn();
  const steps = stepsFor(showGoogle, company.on === true);
  const asked = params.get("step") as StepId | null;
  // ?step=company, пока не знаем, включено ли «О компании»: ждем ответа, а не уводим на первый шаг.
  const step: StepId = asked && (steps.some((s) => s.id === asked) || (asked === "company" && company.on === null)) ? asked : "site";
  // «Пройти по шагам» (guided=1): помощник ведет дальше. Без него шаг открыт напрямую и после сохранения возвращает на экран «Подключения».
  const guided = params.get("guided") === "1";
  const skipped = useSkipped(me.client.id);
  const go = (s: StepId) => setParams(guided ? { step: s, guided: "1" } : { step: s }, { replace: false });
  // Куда вернуться после согласия Яндекса или Google: на этот же шаг, а не на «Обзор» (Issue #577).
  const back = wizardPath(step, guided);
  const advance = (next: StepId, text = "Сохранено") => {
    if (guided) go(next);
    else {
      toast(text);
      nav("/connect");
    }
  };
  const skip = (id: ServiceId, next: StepId) => {
    if (!setSkipped(me.client.id, id, true)) toast("Браузер не дал запомнить пометку: после закрытия страницы она пропадет");
    advance(next, "Пропущено. Вернуться можно на экране «Подключения»");
  };
  // Шаг, пропущенный раньше, человек открыл снова и отдал настройке: пометку снимаем, иначе «Подключения» пишут «пропущено».
  const unskip = (id: ServiceId) => {
    if (skipped.has(id)) setSkipped(me.client.id, id, false);
  };
  const leave = () => nav("/connect");
  // Итог мастера называет способ публикации; ответ сервера нужен только на последнем шаге.
  const kind = publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept);
  const [extras, setExtras] = useState<Extras>({});
  useEffect(() => {
    if (step !== "done" || !me.site) return;
    let alive = true;
    const set = (k: "wordpress" | "blog" | "repo") => (r: Extras[typeof k]) => alive && setExtras((x) => ({ ...x, [k]: r }));
    if (kind === "wordpress") {
      setExtras({ wordpress: { status: "loading" } });
      api.getBlog().then((d) => set("blog")({ status: "ready", data: d }), () => set("blog")({ status: "failed" }));
      api.getWordPressAccess().then((d) => set("wordpress")({ status: "ready", data: d }), () => set("wordpress")({ status: "failed" }));
    } else if (kind === "repo") {
      setExtras({ repo: { status: "loading" } });
      api.getRepoAccess().then((d) => set("repo")({ status: "ready", data: d }), () => set("repo")({ status: "failed" }));
    } else {
      setExtras({ blog: { status: "loading" } });
      api.getBlog().then((d) => set("blog")({ status: "ready", data: d }), () => set("blog")({ status: "failed" }));
    }
    return () => {
      alive = false;
    };
  }, [step, kind, me.site, api]);
  const publishing = publishingLine(me, extras, skipped);
  // Счетчик и сайт может вести «Настройка сайта»: тогда шаг ведет к ней, а не к ручной инструкции (Issue #1206).
  const setupOn = setupMatters(me);
  const setupRaw = useLoadable(() => api.getSiteSetup(), setupOn);
  const setup = setupOn ? setupRaw : undefined;
  const leads = setupLeads(me, setup);

  const ya = yandex(me);
  const yaOk = ya?.status === "connected";
  const { state: disc, retry } = useDiscover(Boolean(me.site) && yaOk && (step === "metrika" || step === "webmaster"), `${me.client.id}|${ya?.updated_at ?? ""}|${me.site?.url ?? ""}`, me.site);
  // Список Яндекса опроверг права на выбранный сайт: сервер это уже записал, перечитываем me, чтобы полоса шагов и
  // «Подключения» сказали то же самое (№1206). Один раз на ответ: если сервер другого мнения, по кругу не ходим.
  const refuted = disc.status === "ready" && disc.staleNote === null && (me.site?.webmaster_rights ?? "ok") === "ok" && disc.data.webmaster.items.some((h) => h.id === me.site?.webmaster_host_id && !h.verified);
  useEffect(() => {
    if (refuted) void refreshQuiet().catch(() => undefined);
  }, [refuted, refreshQuiet]);
  const googleDiscover = useGoogleDiscover(Boolean(me.site) && showGoogle && step === "google" && google(me)?.status === "connected", me.site ? hostOf(me.site.url) : null);

  // Сохраненное сменили в другом окне: нетронутое поле показывает новое, иначе «Дальше» или «Сохранить» вернули бы прежнее.
  const [url, setUrl] = useSaved(me.site?.url ?? "");
  // «не знаю» у сохраненного сайта клиент мог и не выбирать (так заводит сайт «Новый проект»): заранее его не отмечаем
  const [engine, setEngine] = useState<Engine | null>(me.site?.engine && me.site.engine !== "unknown" ? me.site.engine : null);
  const [urlError, setUrlError] = useState<string | null>(null);
  // Что человек выбрал в списке сам, еще не сохранено. null: не выбирал, действует сохраненное.
  const [counterPick, setCounter] = useState<string | null>(null);
  const [hostPick, setHost] = useState<string | null>(null);
  // Итог последнего «Проверить права»: остается на экране, даже когда блок проверки пропал (Issue #454).
  const [rightsCheck, setRightsCheck] = useState<CheckOutcome | null>(null);
  // Что сервер знает о подтверждении сайта (из блока проверки): «подтвержден, но не читается» говорим только про подтвержденный.
  const [wmStatus, setWmStatus] = useState<WebmasterStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  // Отказ относится к шагу, где он случился: на другом шаге, в том числе после «Назад», его не показываем.
  useEffect(() => setSaveError(null), [step]);
  const [probe, setProbe] = useStoredProbe(me.site);
  const [probeBusy, setProbeBusy] = useState(false);
  const [probeNote, setProbeNote] = useState<{ host: string; text: string; limited: boolean } | null>(null);
  const [manualEngine, setManualEngine] = useState(false);
  // Для какого сайта сделан выбор движка: при смене адреса выбор прежнего сайта не переносится (приемка «сломай» PR 911, п. 2)
  const [engineHost, setEngineHost] = useState<string | null>(me.site ? hostOf(me.site.url) : null);

  // Проверка сайта (Issue #110): движок определяется по коду главной, вопрос про движок остается, только если не определился.
  const typed = checkSiteUrl(url);
  const probeForUrl = typed.ok && probeIsFor(probe, typed.url) ? probe : null;
  const detected = engineFromProbe(probeForUrl);
  const savedSame = Boolean(me.site) && typed.ok && hostOf(me.site!.url) === hostOf(typed.url);
  const noteForUrl = typed.ok && probeNote && probeNote.host === hostOf(typed.url) ? probeNote.text : null;
  const choosing = Boolean(probeForUrl) || noteForUrl !== null || savedSame;
  // Выбор клиента главнее автоопределения (поручение владельца 18.12.2026, пункт 1): движок, сохраненный у этого же сайта
  // (кроме «не знаю»), проба молча не перекрывает; расхождение показываем, заменить можно одним нажатием.
  const savedEngine: Engine | null = savedSame && me.site!.engine !== "unknown" ? me.site!.engine : null;
  const detectedDiffers = Boolean(detected) && savedEngine !== null && detected !== savedEngine;
  const typedHost = typed.ok ? hostOf(typed.url) : null;
  const hereEngine = typedHost !== null && engineHost === typedHost ? engine : null;
  const hereManual = manualEngine && typedHost !== null && engineHost === typedHost;
  const pickEngine = (en: Engine | null) => {
    setUrlError(null); // просьба «выберите» выполнена
    setEngine(en);
    setManualEngine(true);
    setEngineHost(typedHost);
  };
  const showEngines = choosing && (!detected || hereManual || detectedDiffers);
  const engineValue: Engine | null = hereManual ? hereEngine : savedEngine ?? detected ?? hereEngine;

  const done = new Set<StepId>();
  if (me.site) done.add("site");
  // Метрика, Вебмастер и Google: то же состояние и те же слова, что в строке «Подключений». Одного выбранного счетчика или сайта мало.
  const trouble = new Map<StepId, string>();
  const googlePicked = Boolean(me.site?.gsc_site_url || me.site?.ga4_property_id);
  for (const v of serviceViews(me, skipped, { setup })) {
    if (v.id !== "metrika" && v.id !== "webmaster" && v.id !== "google") continue;
    if (v.state === "connected" && !v.partial) done.add(v.id);
    else if (v.state === "connected") trouble.set(v.id, badgeOf(v).label.toLowerCase());
    else if (v.state !== "skipped" && (v.id === "google" ? googlePicked || googleTrouble(me) : v.canDisconnect)) trouble.set(v.id, badgeOf(v).label.toLowerCase());
  }
  if (company.confirmed) done.add("company");

  async function save(next: { url?: string; engine?: Engine; counter?: string | null; host?: string | null }, to: StepId) {
    setBusy(true);
    setSaveError(null);
    try {
      await api.saveSite({
        url: next.url ?? me.site?.url ?? "",
        engine: next.engine ?? me.site?.engine ?? "unknown",
        metrika_counter_id: next.counter !== undefined ? next.counter : (me.site?.metrika_counter_id ?? null),
        ...(next.host !== undefined ? { webmaster_host_id: next.host, expected: expectedSite(me.site) } : { expected: expectedButHost(me.site) }),
      });
      await refresh();
      // Сохранено или сброшено вместе с адресом: дальше действует то, что на сервере, а не выбор в памяти экрана.
      if (next.counter !== undefined) setCounter(null);
      if (next.host !== undefined) setHost(null);
      if (next.counter) setSkipped(me.client.id, "metrika", false);
      if (next.host) setSkipped(me.client.id, "webmaster", false);
      advance(to);
    } catch (e) {
      setSaveError(errorText(e));
      if (isSiteChanged(e)) void refreshQuiet().catch(() => undefined);
    } finally {
      setBusy(false);
    }
  }

  /** again: старый ответ при ограничении частоты не выдаем за новую проверку. */
  async function runProbe(address: string, again = false) {
    const host = hostOf(address);
    setProbeBusy(true);
    setProbeNote(null);
    setSaveError(null);
    try {
      setProbe(await api.probeSite(address));
    } catch (e) {
      let last: SiteProbe | null = null;
      if (!again && e instanceof ApiRequestError && e.code === "rate_limited") last = await api.getProbe().catch(() => null);
      if (probeIsFor(last, address)) setProbe(last);
      else
        setProbeNote({
          host,
          limited: e instanceof ApiRequestError && e.code === "rate_limited",
          text:
            e instanceof ApiRequestError && e.code === "rate_limited"
              ? "Проверку сайта можно запускать раз в полминуты. Выберите движок сами или повторите через минуту."
              : "Проверка сайта сейчас недоступна. Выберите движок сами: на остальные шаги это не влияет.",
        });
    } finally {
      setProbeBusy(false);
    }
  }

  /** Код поставили или счетчик создали: перечитать и главную страницу, и список счетчиков аккаунта. */
  async function recheckMetrika(address: string) {
    await runProbe(address, true);
    retry();
  }

  function submitSite(e: React.FormEvent) {
    e.preventDefault();
    const c = checkSiteUrl(url);
    if (!c.ok) {
      setUrlError(c.message);
      return;
    }
    setUrlError(null);
    if (!choosing) {
      void runProbe(c.url);
      return;
    }
    if (!engineValue) {
      setUrlError("Выберите, на чем сделан сайт. Если не знаете, так и отметьте.");
      return;
    }
    // Новый адрес: выбранные для прежнего сайта счетчик и сайт Вебмастера не переносим.
    const same = savedSame;
    void save({ url: c.url, engine: engineValue, counter: same ? undefined : null, host: same ? undefined : null }, "metrika");
  }

  // После аналитики и до публикации: «О компании» (решение 935, раздел 6.1), если включено для клиента.
  const afterGoogle: StepId = company.on ? "company" : "access";
  const afterWebmaster: StepId = showGoogle ? "google" : afterGoogle;
  const siteHost = me.site ? hostOf(me.site.url) : "";
  const siteProbe = me.site && probeIsFor(probe, me.site.url) ? probe : null;
  const metrikaRes = disc.status === "ready" ? disc.data.metrika : null;
  const wv = webmasterVerdict(disc.status === "ready" ? disc.data.webmaster : null, siteHost);
  // Последняя проверка или сбор не подтвердили права на сайт (Issue #454): кнопка «Проверить права» нужна, даже если в списке сайт отмечен подтвержденным.
  const rights = webmasterRights(me.site);
  // «Яндекс проверяет» это прошлый ответ, а свежий список уже говорит «подтвержден». Настройка сайта перечитает его
  // сама, поэтому оба рядом не показываем (№1206). Без настройки кнопка «Проверить права» остается.
  const rightsStale = rights === "checking" && wv.kind === "verified" && leads.webmaster !== null && (leads.webmaster === "loading" || leads.webmaster.self);
  const rightsProblem = rights && rights !== "ok" && !rightsStale ? rights : null;
  // Один вывод на экране: плашка о правах главнее общего «сайт подтвержден»; если «не подтвержден» уже сказано плашкой списка, не повторяем.
  const confirmed = wmStatus !== null && wmStatus.state !== "not_started" && wmStatus.state !== "failed" && wmStatus.state !== "checking";
  // Права не подтверждены: про отказ в чтении не пишем, такого отказа не было (Issue #771).
  const unconfirmedText = wmStatus?.state === "checking" ? "Яндекс еще проверяет права на сайт" : wmStatus?.state === "not_started" || wmStatus?.state === "failed" ? "Права на сайт в Вебмастере не подтверждены" : null;
  const rightsRead = rightsProblem === "needs_confirm" && wv.kind === "verified" && confirmed;
  const rightsSaid = rightsProblem === "needs_confirm" && (wv.kind === "unverified" || wv.kind === "absent");
  // setup: код и проверка в карточке «Настройка сайта», вторую просьбу и вторую кнопку не показываем
  const showVerify = Boolean(me.site) && rightsProblem !== "setup" && (Boolean(rightsProblem) || (disc.status === "ready" && (wv.kind === "absent" || wv.kind === "unverified")));
  // Выбирается заранее только единственный подходящий и ничем не занятый (Issue #494); сохранение только по кнопке «Все верно».
  const savedCounter = me.site?.metrika_counter_id ?? null;
  const savedHost = me.site?.webmaster_host_id ?? null;
  const counterSplit = metrikaRes?.status === "ok" ? splitResources(metrikaRes.items, (x) => x.id === savedCounter) : null;
  const webmasterRes = disc.status === "ready" ? disc.data.webmaster : null;
  const hostSplit = webmasterRes?.status === "ok" ? splitResources(webmasterRes.items, (x) => x.id === savedHost, (x) => x.verified) : null;
  // Выбор действует, пока его подтверждает последний поиск: пропавший счетчик и сайт, который больше не подтвержден, не
  // отправляем (№1206). Сохраненное раньше молча не снимаем.
  const counter = counterPick !== null && counterSplit?.pickable.some((x) => x.id === counterPick) ? counterPick : savedCounter;
  const host = hostPick !== null && hostSplit?.pickable.some((x) => x.id === hostPick) ? hostPick : savedHost;
  // Список еще ищем или он не получен: подтвердить выбор нечем, а молча отправить вместо него сохраненное нельзя.
  const answered = (r: { status: string } | null) => r?.status === "ok" || r?.status === "none";
  const counterUnsure = counterPick !== null && counterPick !== counter && !answered(metrikaRes);
  const hostUnsure = hostPick !== null && hostPick !== host && !answered(webmasterRes);
  const mv = metrikaVerdict(siteProbe, metrikaRes, siteHost, counter ?? counterSplit?.sole?.id ?? null);
  // Из нескольких подходящих заранее берем тот, что нашли в коде сайта.
  const foundInCode = mv.kind === "match" ? counterSplit?.pickable.find((x) => x.id === mv.counterId)?.id : undefined;
  const counterValue = counter ?? counterSplit?.sole?.id ?? foundInCode ?? null;
  const hostValue = host ?? hostSplit?.sole?.id ?? null;
  // Сохраненный раньше выбор, не относящийся к сайту, повторно не сохраняем: сначала замена.
  const counterStale = counterValue !== null && Boolean(counterSplit?.stale.some((x) => x.id === counterValue));
  const hostStale = hostValue !== null && Boolean(hostSplit?.stale.some((x) => x.id === hostValue));
  // Подходящего нет (список пуст или в нем только чужое): возможно, вошли не в тот аккаунт (Issue #578). Сбой поиска сюда не относится.
  const metrikaNoFit = yaOk && (metrikaRes?.status === "none" || (metrikaRes?.status === "ok" && counterSplit !== null && counterSplit.pickable.length === 0 && counterSplit.stale.length === 0 && !counterSplit.list.some((x) => x.id === savedCounter)));
  // Визиты сайта видны в счетчике с другим адресом: «счетчика нет, создайте» было бы неправдой.
  const byVisits = counterSplit?.pickable.some((x) => resourceKind(x) === "by_data") ?? false;
  const visitsUnread = metrikaRes?.status === "ok" && metrikaRes.items.some((x) => x.by_data === null);
  const webmasterNoFit = yaOk && (webmasterRes?.status === "none" || (webmasterRes?.status === "ok" && hostSplit !== null && hostSplit.pickable.length === 0 && hostSplit.stale.length === 0 && wv.kind !== "unverified"));
  // Выбирать нечего, а счетчик или сайт ведет настройка: вместо «как создать» ее шаг. Нашлось подходящее: выбор остается.
  // На сайте чужой счетчик или, возможно, стоит невидимый нам: новый без отдельного согласия не создаем, поэтому не обещаем, а говорим только, что нужно.
  const foreign = mv.kind === "foreign" || (mv.kind === "no_data" && Boolean(mv.installed || mv.maybe));
  const setupNow = setup?.status === "ready" ? setup.data : null;
  // Новый счетчик предлагаем, только когда знаем, что его нет: сайт прочитан, список полный (Яндекс отдает до 100), подходящий не занят другим проектом.
  const noCounter = mv.kind === "not_found" && !mv.busy && !mv.choose && !savedCounter && (metrikaRes?.items.length ?? 0) < 100;
  const mk = leads.metrika !== "loading" ? leads.metrika ?? (!noCounter ? null : startLead(me, setupNow, "counter_create", guided)) : null;
  const counterLead = metrikaNoFit && mk && !(foreign && mk.self) ? (foreign ? { ...mk, note: mk.ask } : mk) : null;
  const wmLead = leads.webmaster !== "loading" && !rightsStale ? leads.webmaster : null;
  const hostLead = webmasterNoFit ? wmLead ?? (savedHost === null ? startLead(me, setupNow, "webmaster_add", guided) : null) : null;
  // Кто ведет шаг, еще не знаем: инструкция «создайте сами» не мелькает.
  const counterWait = metrikaNoFit && leads.metrika === "loading";
  const hostWait = webmasterNoFit && leads.webmaster === "loading";
  // Последний шаг: счетчик или сайт в Вебмастере еще не выбраны, а настройка сделает это сама после одного нажатия.
  const startCounter = !savedCounter && siteProbe?.status === "ok" && siteProbe.counters.status === "not_in_html" ? startLead(me, setupNow, "counter_create") : null;
  const startHost = savedHost ? null : startLead(me, setupNow, "webmaster_add");
  const toStart = startCounter ?? startHost;
  const counterRow = (c: MetrikaCounter) => (
    <>
      <b>{c.name}</b> <span className="mono xs muted">№ {c.id}</span>
      <div className="sub">{c.site}</div>
      {resourceKind(c) !== "foreign" && (c.fits === true || c.suggested || (siteHost !== "" && hostOf(c.site) === siteHost)) && <Badge tone="ok">Совпадает с вашим сайтом</Badge>}
    </>
  );
  const hostRow = (h: WebmasterHost) => (
    <>
      <b>{h.url.replace(/^https?:\/\//, "")}</b>{" "}
      {h.verified ? <Badge tone="ok">Сайт подтвержден</Badge> : <Badge tone="warn">Сайт еще не подтвержден в Вебмастере</Badge>}
      {resourceKind(h) !== "foreign" && (h.fits === true || h.suggested || (siteHost !== "" && hostOf(h.url) === siteHost)) && <Badge tone="ok">Совпадает с вашим сайтом</Badge>}
      {!h.verified && resourceKind(h) !== "foreign" && (
        <div className="sub">
          Выбрать нельзя, пока сайт не подтвержден в Вебмастере. <Link to={guideUrl(GUIDE.webmasterVerify)}>Как подтвердить</Link>
        </div>
      )}
    </>
  );
  const verifyShown = showVerify && !(hostLead && savedHost === null && !hostLead.manual);
  const counterAuto = counter === null && counterValue !== null && counterValue === counterSplit?.sole?.id;
  const hostAuto = host === null && hostValue !== null && hostValue === hostSplit?.sole?.id;

  return (
    <>
      <PageHead title="Подключения" sub="Основные пароли мы не просим. Данные аналитики читаем, отправляем в Вебмастер карту сайта и просим Яндекс зайти на новые и исправленные страницы. Создать счетчик или подтвердить сайт можем лишь после вашего разрешения.">
        <Link className="btn ghost" to="/connect">
          Все подключения
        </Link>
      </PageHead>
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <div className="wizard">
        {guided && <Stepper current={step} done={done} trouble={trouble} skipped={skipped} steps={steps} accessKey={otherEngine ? "blog" : "access"} onGo={go} />}

        {!yaOk && (step === "metrika" || step === "webmaster") && (
          <Banner kind="warn">
            Доступ к Яндексу сейчас не действует ({ya ? (ya.status === "revoked" ? "отозван" : "нужно действие или ошибка") : "не подключен"}).{" "}
            {ya?.delegated ? (
              <Link className="btn sm" style={{ marginLeft: 6 }} to={ACCESS_INVITE_PATH}>
                Запросить доступ
              </Link>
            ) : (
              <button className="btn sm" style={{ marginLeft: 6 }} onClick={() => void beginConnect(api, back).catch((e) => setSaveError(errorText(e)))}>
                Подключить Яндекс
              </button>
            )}
            {needsYandexHint(me) && (
              <>
                <br />
                {EMAIL_USER_YANDEX_HINT}
              </>
            )}
          </Banner>
        )}

        {step === "site" && (
          <form className="card stack" onSubmit={submitSite} noValidate aria-labelledby="s1">
            <h2 id="s1">
              Ваш сайт
            </h2>
            <div className="field">
              <label htmlFor="site-url">Адрес сайта</label>
              <input id="site-url" className={`input ${urlError ? "invalid" : ""}`} inputMode="url" autoComplete="url" autoFocus={guided && !me.site} placeholder="company.ru" value={url} onChange={(e) => setUrl(e.target.value)} aria-invalid={Boolean(urlError)} aria-describedby={urlError ? "site-err" : undefined} />
            </div>
            {probeBusy && (
              <div role="status">
                <LoadingBlock rows={1} label="Смотрим ваш сайт: движок и счетчик Метрики. Это до полуминуты" />
              </div>
            )}
            {!probeBusy && probeForUrl && probeForUrl.status === "ok" && detectedDiffers && engineValue !== detected && (
              <Banner kind="info">
                Вы указали: <b>{ENGINE_LABEL[engineValue ?? savedEngine!]}</b>. По коду сайта похоже на <b>{ENGINE_LABEL[detected!]}</b>. Оставляем ваш выбор.{" "}
                <button type="button" className="btn sm ghost" onClick={() => pickEngine(detected)}>
                  Это {ENGINE_LABEL[detected!]}
                </button>
              </Banner>
            )}
            {!probeBusy && probeForUrl && probeForUrl.status === "ok" && detected && !hereManual && !detectedDiffers && (
              <Banner kind="info">
                Определили по коду сайта: <b>{ENGINE_LABEL[detected]}</b>
                {probeForUrl.checked_at ? ` (проверено ${fmtDate(probeForUrl.checked_at)})` : ""}.{" "}
                <button type="button" className="btn sm ghost" onClick={() => pickEngine(detected)}>
                  Это не так
                </button>
              </Banner>
            )}
            {!probeBusy && probeForUrl && probeForUrl.status === "ok" && !detected && (
              <Banner kind="info">По коду сайта движок определить не удалось. Выберите сами, на остальные шаги это не влияет.</Banner>
            )}
            {!probeBusy && probeForUrl && probeForUrl.status !== "ok" && (
              <Banner kind="info">Сайт проверить не удалось. {probeForUrl.reason ? `${sentence(probeForUrl.reason)} ` : ""}Выберите, на чем он сделан, сами.</Banner>
            )}
            {!probeBusy && noteForUrl && <Banner kind="info">{noteForUrl}</Banner>}
            {!probeBusy && probeForUrl && (probeForUrl.status === "ok" || probeForUrl.domain || probeForUrl.blog) && <Found probe={probeForUrl} leads={leads} />}
            {showEngines && !probeBusy && (
              <>
                <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
                  <legend className="label" style={{ marginBottom: 8 }}>
                    На чем сделан сайт
                  </legend>
                  {ENGINES.map((en) => (
                    <label key={en}>
                      <input type="radio" name="engine" checked={engineValue === en} onChange={() => pickEngine(en)} />
                      <span>
                        {ENGINE_LABEL[en]}
                        {en === "unknown" && <span className="sub"> · тоже подойдет</span>}
                        {en === "static" && <span className="sub"> · Astro, Hugo, Next.js и другие генераторы</span>}
                      </span>
                    </label>
                  ))}
                </fieldset>
                {engineValue === "unknown" && <Banner kind="info">Это не помешает: нажмите «{guided ? "Дальше" : "Сохранить"}». Узнать точно можно у того, кто делал сайт: ответ меняется здесь же.</Banner>}
              </>
            )}
            {!choosing && !probeBusy && <p className="hint">Движок и счетчик Метрики определим сами. Вход на сайт и пароли для этого не нужны.</p>}
            {urlError && (
              <p id="site-err" className="error-text" role="alert">
                {withContact(urlError)}
              </p>
            )}
            {saveError && <Banner kind="crit">{saveError}</Banner>}
            <div className="row">
              <button className="btn primary" type="submit" disabled={busy || probeBusy}>
                {busy ? "Сохраняем…" : probeBusy ? "Проверяем…" : choosing ? (guided ? "Дальше" : "Сохранить") : "Проверить сайт"}
              </button>
              {choosing && typed.ok && (
                <button className="btn ghost" type="button" disabled={busy || probeBusy} onClick={() => void runProbe(typed.url)}>
                  Проверить сайт заново
                </button>
              )}
            </div>
          </form>
        )}

        {step === "metrika" && !me.site && <NeedSite id="s2" title="Яндекс Метрика" skippable onSkip={() => skip("metrika", "webmaster")} onBack={leave} />}
        {step === "metrika" && me.site && (
          <section className="card stack" aria-labelledby="s2">
            <h2 id="s2">
              Яндекс Метрика
            </h2>
            {(disc.status === "loading" || counterWait) && <LoadingBlock rows={2} label={counterWait ? LEAD_LOADING : "Ищем счетчики на подключенном Яндексе"} />}
            {disc.status === "failed" && <ErrorState title="Не удалось найти счетчики" hint={disc.message} onRetry={retry} />}
            {disc.status === "ready" && !counterWait && (
              <>
                {disc.staleNote && <Banner kind="info">{disc.staleNote}</Banner>}
                {counterLead && <LeadBanner lead={counterLead} />}
                {!((counterLead || byVisits) && mv.kind === "not_found") && <MetrikaVerdictBanner verdict={mv} probe={siteProbe} site={siteHost} listed={!counterLead && !byVisits && !visitsUnread} />}
                {mv.kind !== "match" && (
                  <div className="row">
                    <button className="btn sm" type="button" disabled={busy || probeBusy} onClick={() => void recheckMetrika(me.site!.url)}>
                      {probeBusy ? "Проверяем…" : "Проверить еще раз"}
                    </button>
                    {probeNote?.host === siteHost && <span className="small" role="status">{probeNote.limited ? "Сайт можно проверять раз в полминуты. Подождите и нажмите еще раз." : "Проверка сайта сейчас недоступна. Попробуйте позже."}</span>}
                  </div>
                )}
                {counterLead ? (
                  <>
                    {counterLead.manual && (
                      <p className="small muted">
                        Не получается: <Link to={guideUrl(GUIDE.metrikaCreate)}>как создать и поставить счетчик самому</Link>.
                      </p>
                    )}
                    {!leads.metrika && <OthersToggle items={counterSplit?.hidden ?? []} idOf={(x) => x.id} render={counterRow} />}
                  </>
                ) : (
                  <ResourceBlock
                    result={disc.data.metrika}
                    title="Счетчики на подключенном Яндексе"
                    none={
                      mv.kind === "foreign" ? (
                        // Что счетчик стоит на сайте, но не на этом аккаунте, уже сказано в плашке выше.
                        <>Счетчиков на этом Яндекс-аккаунте нет.</>
                      ) : mv.kind === "no_data" && mv.installed ? (
                        <>
                          Счетчиков на этом Яндекс-аккаунте нет. Новый не создавайте: проверьте вставку, которая уже есть на сайте. Если ее счетчик на другом аккаунте, <Link to={guideUrl(GUIDE.foreignAccount)}>что делать</Link>.
                        </>
                      ) : mv.kind === "no_data" && mv.maybe ? (
                        <>
                          Счетчиков на этом Яндекс-аккаунте нет. Сначала проверьте, не стоит ли на сайте другой счетчик, например в тег-менеджере: второй не нужен. Если точно нет, <Link to={guideUrl(GUIDE.metrikaCreate)}>как создать и поставить</Link>.
                        </>
                      ) : metrikaGuide(mv) ? (
                        // Нужная инструкция уже показана выше, под результатом проверки сайта: второй раз не повторяем.
                        <>Счетчиков на этом Яндекс-аккаунте нет.</>
                      ) : (
                        <>
                          Счетчиков на этом Яндекс-аккаунте нет. <Link to={guideUrl(GUIDE.metrikaCreate)}>Как создать и поставить счетчик</Link>. Если Метрика на другом аккаунте,{" "}
                          <Link to={guideUrl(GUIDE.foreignAccount)}>что делать</Link>.
                        </>
                      )
                    }
                    noFit={
                      mv.kind === "foreign" ? (
                        // Счетчик стоит на сайте, но его нет на аккаунте: ставить второй счетчик не нужно, скорее всего вошли не в тот аккаунт.
                        <>На этом Яндекс-аккаунте счетчика № {mv.counterId}, который стоит на вашем сайте, нет. Новый счетчик ставить не нужно: подключите аккаунт, на котором он заведен, или Метрику позже.</>
                      ) : visitsUnread ? (
                        <>
                          Проверить все счетчики этого Яндекс-аккаунта не удалось: нужный может быть среди них. Повторите поиск позже или впишите адрес сайта в настройки своего счетчика в Метрике. Новый пока не создавайте.
                        </>
                      ) : mv.kind === "no_data" && mv.installed ? (
                        <>
                          На этом Яндекс-аккаунте счетчика для этого сайта нет. Новый не создавайте: проверьте вставку, которая уже есть на сайте. Если ее счетчик на другом аккаунте, <Link to={guideUrl(GUIDE.foreignAccount)}>что делать</Link>.
                        </>
                      ) : mv.kind === "no_data" && mv.maybe ? (
                        <>
                          На этом Яндекс-аккаунте счетчика для этого сайта нет. Сначала проверьте, не стоит ли на сайте другой счетчик, например в тег-менеджере: второй не нужен. Если точно нет, <Link to={guideUrl(GUIDE.metrikaCreate)}>как создать и поставить</Link>.
                        </>
                      ) : (
                        <>
                          В аккаунте нет счетчика для этого сайта: установите его на сайт{metrikaGuide(mv) ? "" : <> (<Link to={guideUrl(GUIDE.metrikaCreate)}>как это сделать</Link>)</>} или подключите без аналитики позже.
                        </>
                      )
                    }
                    value={counterValue}
                    onPick={setCounter}
                    savedId={savedCounter}
                    staleWhat={(c) => <>Выбранный счетчик «{c.name}» № {c.id}</>}
                    staleNone={<>Подходящего счетчика на аккаунте нет: добавьте счетчик этого сайта на аккаунт Яндекса или подключите Метрику позже.</>}
                    replaceLabel={(c) => <>«{c.name}» № {c.id}</>}
                    render={counterRow}
                  />
                )}
                {metrikaNoFit && <OtherAccount service="yandex" busy={busy} onSwitch={() => void beginConnect(api, back).catch((e) => setSaveError(errorText(e)))} />}
                {disc.data.metrika.status === "error" && (
                  <div className="row">
                    <button className="btn" onClick={retry}>
                      Повторить поиск
                    </button>
                  </div>
                )}
              </>
            )}
            {saveError && <Banner kind="crit">{saveError}</Banner>}
            <div className="row">
              {counterLead ? (
                <LeadButtons lead={counterLead} onTake={() => unskip("metrika")} onSkip={() => skip("metrika", "webmaster")} onNext={guided ? () => go("webmaster") : undefined} />
              ) : (
                <>
                  <button className="btn primary" disabled={busy || !counterValue || counterStale || counterUnsure} onClick={() => void save({ counter: counterValue }, "webmaster")}>
                    {busy ? "Сохраняем…" : counterAuto ? "Все верно" : guided ? "Дальше" : "Сохранить"}
                  </button>
                  <button className="btn ghost" onClick={() => skip("metrika", "webmaster")}>
                    Пропустить, подключу позже
                  </button>
                </>
              )}
              <button className="btn ghost" onClick={() => (guided ? go("site") : leave())}>
                {guided ? "Назад" : "К подключениям"}
              </button>
            </div>
            <p className="hint">Без Метрики не будет данных о посещаемости и заявках.</p>
          </section>
        )}

        {step === "webmaster" && !me.site && <NeedSite id="s3" title="Яндекс Вебмастер" skippable onSkip={() => skip("webmaster", afterWebmaster)} onBack={leave} />}
        {step === "webmaster" && me.site && (
          <section className="card stack" aria-labelledby="s3">
            <h2 id="s3">
              Яндекс Вебмастер
            </h2>
            {!rightsRead && me.membership_role === "owner" && me.site.webmaster_host_id && !ya?.scopes.includes("webmaster:verify") && (
              <div className="stack">
                <p className="small" style={{ margin: 0 }}>
                  Для статистики поиска и индексации нужно дополнительное разрешение Яндекса.
                  Оно также позволяет добавлять сайты. Echo AI читает данные, отправляет в Вебмастер карту
                  вашего сайта и просит Яндекс зайти на новые и исправленные страницы. Выберите тот же аккаунт Яндекса, что и для Метрики.
                </p>
                <button className="btn sm" disabled={busy}
                  onClick={() => void beginConnect(api, back, "statistics").catch((e) => setSaveError(errorText(e)))}>
                  Разрешить доступ к статистике Вебмастера
                </button>
              </div>
            )}
            {rightsRead && <RightsReadRefused onReconnect={me.membership_role === "owner" ? () => void beginConnect(api, back, "statistics").catch((e) => setSaveError(errorText(e))) : undefined} />}
            {wmLead && savedHost !== null && rightsProblem !== "setup" && <LeadBanner lead={wmLead} />}
            {rightsProblem && !rightsRead && !rightsSaid && (rightsProblem === "setup" || !wmLead) && (rightsProblem === "setup"
              ? <Banner kind="info">{WEBMASTER_RIGHTS.setup.what}. Код в «Подключениях», в карточке <Link to={SITE_SETUP_PATH}>«Настройка сайта»</Link>.</Banner>
              : <Banner kind="warn">{(rightsProblem === "needs_confirm" && unconfirmedText) || WEBMASTER_RIGHTS[rightsProblem].what}. Проверить права можно кнопкой ниже.</Banner>)}
            {(disc.status === "loading" || hostWait) && <LoadingBlock rows={2} label={hostWait ? LEAD_LOADING : "Ищем сайты в Вебмастере"} />}
            {disc.status === "failed" && <ErrorState title="Не удалось найти сайты" hint={disc.message} onRetry={retry} />}
            {disc.status === "ready" && !hostWait && (
              <>
                {disc.staleNote && <Banner kind="info">{disc.staleNote}</Banner>}
                {hostLead && savedHost === null && <LeadBanner lead={hostLead} />}
                {!hostLead && (!rightsProblem || rightsSaid) && !(wmLead && savedHost !== null) && <WebmasterVerdictBanner verdict={wv} listed={disc.data.webmaster.status === "ok"} />}
                {hostLead && !wmLead && <OthersToggle items={hostSplit?.hidden ?? []} idOf={(x) => x.id} render={hostRow} />}
                {!hostLead && (
                  <ResourceBlock
                    result={disc.data.webmaster}
                    title="Сайты в Вебмастере"
                    none={
                      <>
                        В Вебмастере на этом аккаунте сайтов нет. <Link to={guideUrl(GUIDE.webmasterVerify)}>Как добавить сайт и подтвердить его</Link>.
                      </>
                    }
                    noFit={
                      wv.kind === "absent" ? (
                        // Что сайта нет и как его добавить, уже сказано в плашке выше: второй раз не повторяем.
                        <>Подходящего сайта нет.</>
                      ) : (
                        <>
                          Вашего сайта в Вебмастере на этом аккаунте нет. <Link to={guideUrl(GUIDE.webmasterVerify)}>Как добавить сайт и подтвердить его</Link>.
                        </>
                      )
                    }
                    value={hostValue}
                    onPick={setHost}
                    savedId={savedHost}
                    canPick={(h) => h.verified}
                    staleWhat={(h) => <>Выбранный сайт {h.url.replace(/^https?:\/\//, "")}</>}
                    staleNone={<>Подходящего сайта в Вебмастере нет: добавьте сайт клиента в Вебмастер и подтвердите его, или подключите Вебмастер позже.</>}
                    replaceLabel={(h) => <>{h.url.replace(/^https?:\/\//, "")}</>}
                    render={hostRow}
                  />
                )}
                {webmasterNoFit && <OtherAccount service="yandex" busy={busy} onSwitch={() => void beginConnect(api, back).catch((e) => setSaveError(errorText(e)))} />}
                {disc.data.webmaster.status === "error" && (
                  <div className="row">
                    <button className="btn" onClick={retry}>
                      Повторить поиск
                    </button>
                  </div>
                )}
              </>
            )}
            {verifyShown && (
              <WebmasterVerify
                byLink={Boolean(ya?.delegated)}
                primary={Boolean(rightsProblem) && !wmLead}
                onChecked={setRightsCheck}
                onChanged={() => void refreshQuiet()}
                onStatus={setWmStatus}
                onVerified={() => {
                  void refresh();
                  retry();
                }}
              />
            )}
            {rightsCheck && (
              <div role="status">
                <Banner kind={rightsCheck.tone === "ok" ? "info" : "warn"}>{rightsCheck.text}</Banner>
              </div>
            )}
            {saveError && <Banner kind="crit">{saveError}</Banner>}
            <div className="row">
              {hostLead ? (
                <LeadButtons lead={hostLead} onTake={() => unskip("webmaster")} onSkip={() => skip("webmaster", afterWebmaster)} onNext={guided ? () => go(afterWebmaster) : undefined} />
              ) : (
                <>
                  <button className={rightsProblem ? "btn" : "btn primary"} disabled={busy || !hostValue || hostStale || hostUnsure} onClick={() => void save({ host: hostValue }, afterWebmaster)}>
                    {busy ? "Сохраняем…" : hostAuto ? "Все верно" : guided ? "Дальше" : "Сохранить"}
                  </button>
                  <button className="btn ghost" onClick={() => skip("webmaster", afterWebmaster)}>
                    Пропустить, подключу позже
                  </button>
                </>
              )}
              <button className="btn ghost" onClick={() => (guided ? go("metrika") : leave())}>
                {guided ? "Назад" : "К подключениям"}
              </button>
            </div>
          </section>
        )}

        {step === "google" && showGoogle && !me.site && <NeedSite id="s-g" title={googleTitle(me)} skippable onSkip={() => skip("google", afterGoogle)} onBack={leave} />}
        {step === "google" && showGoogle && me.site && (
          <GoogleStep
            key={hostOf(me.site.url)}
            discover={googleDiscover}
            guided={guided}
            back={back}
            onNext={(saved) => advance(afterGoogle, saved ? "Сохранено" : "Ничего не изменилось")}
            onSkip={() => skip("google", afterGoogle)}
            onBack={() => (guided ? go("webmaster") : leave())}
          />
        )}

        {step === "company" && company.on === null && <LoadingBlock rows={4} label="Загружаем сведения о компании" />}
        {step === "company" && company.on === true && (
          <CompanyStep onNext={() => advance("access", "Подтверждено")} onLater={() => advance("access", "Сведения о компании можно дополнить в «Настройках»")} />
        )}

        {step === "access" && !me.site && <NeedSite id="s4" title="Подключение блога" skippable onSkip={() => skip("access", "done")} onBack={leave} />}
        {step === "access" && me.site && (
          <AccessStep
            key={me.site.url} // другой сайт: статус и карточки прежнего не показываем (№1206)
            guided={guided}
            onNext={() => advance("done", "Готово")}
            onSkip={() => skip(publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept) === "blog" ? "blog" : "access", "done")}
            onBack={() => (guided ? go(company.on ? "company" : afterWebmaster === "google" ? "google" : "webmaster") : leave())}
          />
        )}

        {step === "done" && (
          <section className="card stack" aria-labelledby="s5">
            <h2 id="s5">
              Подключение сохранено
            </h2>
            <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
              <li>Сайт: {me.site ? me.site.url : "нет данных"}</li>
              <li>Метрика: {metrikaLine(me) ?? (skipped.has("metrika") ? "пропущена, можно подключить позже" : leadLine(leads.metrika) ?? "не подключена")}</li>
              <li style={{ overflowWrap: "anywhere" }}>Вебмастер: {me.site?.webmaster_host_id && !(skipped.has("webmaster") && leads.webmaster) ? leadLine(leads.webmaster) ?? webmasterLine(me) : skipped.has("webmaster") ? "пропущен, можно подключить позже" : leadLine(leads.webmaster) ?? "не подключен"}</li>
              {showGoogle && <GoogleLines me={me} />}
              <li>{publishing}</li>
              <li>Соцсети для анонсов: <Link to="/connect#telegram">подключить Telegram, ВКонтакте или Дзен</Link></li>
            </ul>
            {toStart && <p className="small" style={{ margin: 0 }}>{[startCounter && "Метрика", startHost && "Вебмастер"].filter(Boolean).join(" и ")}: нажмите «Настроить сайт» и дайте разрешение. Что сможем, подключим сами, а если понадобится ваш шаг, напишем какой.</p>}
            <div className="row">
              {toStart && <Link className="btn primary" to={toStart.to}>{toStart.label}</Link>}
              {!company.confirmed && (
                <button
                  className={toStart ? "btn" : "btn primary"}
                  onClick={() => {
                    toast("Дальше: бриф о компании");
                    nav("/brief");
                  }}
                >
                  Заполнить бриф
                </button>
              )}
              <Link className={company.confirmed && !toStart ? "btn primary" : "btn ghost"} to={siteOverviewPath(me)}>
                На обзор
              </Link>
              <Link className="btn ghost" to="/connect">
                Все подключения
              </Link>
            </div>
          </section>
        )}
        <HelpAsk topic={resolveTopic(new URLSearchParams({ from: placeOf("/connect", `?step=${step}`) }), me.site?.engine, me.site?.blog_place, me.site?.repo_kept).topic.id} place={placeOf("/connect", `?step=${step}`)} />
      </div>
    </>
  );
}

/** Шаг ведет «Настройка сайта»: что происходит и чего она ждет. Подробности и кнопка дела в ее карточке. */
function LeadBanner({ lead }: { lead: SetupLead }) {
  return (
    <Banner kind={lead.self ? "info" : "warn"}>
      {lead.note}. {lead.self ? "Сейчас от вас ничего не нужно." : <>Что сделать, написано в карточке <Link to={lead.to}>«Настройка сайта»</Link>.</>}
    </Banner>
  );
}
const leadLine = (l: SetupLead | "loading" | null) => {
  const note = l === "loading" ? LEAD_LOADING : l?.note;
  return note ? `${note.charAt(0).toLowerCase()}${note.slice(1)}` : null;
};
/** «Дальше» пометку «пропущено» не ставит и не снимает: счетчик или сайт найдет настройка. */
function LeadButtons({ lead, onTake, onSkip, onNext }: { lead: SetupLead; onTake: () => void; onSkip: () => void; onNext?: () => void }) {
  return (
    <>
      {!(lead.self && onNext) && <Link className="btn primary" to={lead.to} onClick={onTake}>{lead.label}</Link>}
      {onNext && <button className={`btn ${lead.self ? "primary" : "ghost"}`} onClick={onNext}>Дальше</button>}
      <button className="btn ghost" onClick={onSkip}>Пропустить, подключу позже</button>
    </>
  );
}

const ago = (p: SiteProbe | null) => (p?.checked_at ? ` Проверено ${fmtDate(p.checked_at)}.` : "");

/** Результат пробы сайта рядом со списком счетчиков аккаунта: четыре случая из Issue #110, нет данных не равно «нет счетчика». */
function MetrikaVerdictBanner({ verdict, probe, site, listed }: { verdict: MetrikaVerdict; probe: SiteProbe | null; site: string; listed: boolean }) {
  const guide = metrikaGuide(verdict);
  const link = (text: string) => guide && <Link className="btn sm" to={guideUrl(guide.id, { counter: guide.counter, site })}>{text}</Link>;
  switch (verdict.kind) {
    case "match":
      return (
        <Banner kind="info">
          Нашли на вашем сайте счетчик № <b>{verdict.counterId}</b>.{ago(probe)}
        </Banner>
      );
    case "foreign":
      return (
        <Banner kind="warn">
          <p>
            Нашли на вашем сайте счетчик № <b>{verdict.counterId}</b>, но на подключенном Яндексе его нет. Скорее всего он заведен на другом аккаунте.{ago(probe)}
          </p>
          <p>{link("Что делать")}</p>
        </Banner>
      );
    case "found_unchecked":
      return (
        <Banner kind="info">
          На вашем сайте стоит счетчик № <b>{verdict.counterId}</b>. Есть ли он на подключенном Яндексе, проверить не удалось: нет данных. {listed && "Ниже счетчики, подходящие к адресу вашего сайта; можно повторить поиск."}{ago(probe)}
        </Banner>
      );
    case "not_found":
      return (
        <Banner kind="info">
          <p>
            В коде главной страницы счетчик не найден.
            {verdict.accountCounterId ? ` На подключенном Яндексе есть счетчик № ${verdict.accountCounterId} для этого сайта: возможно, код на сайт не поставлен.` : verdict.choose ? " На подключенном Яндексе несколько подходящих счетчиков: выберите нужный ниже, и мы покажем, как поставить его код." : verdict.busy ? " Подходящий счетчик на аккаунте есть, но он занят другим вашим проектом." : ""} Если счетчик подключен через тег-менеджер или подгружается скриптом, так мы его не увидим.{ago(probe)}
          </p>
          {guide && <p>{link(verdict.accountCounterId ? "Как поставить код счетчика" : "Как создать и поставить счетчик")}</p>}
        </Banner>
      );
    default:
      // Сайт прочитан, но счетчика в коде не видно: это не «сайт проверить не удалось» (Issue #578).
      return probe && probe.status !== "ok" ? (
        <Banner kind="info">Сайт проверить не удалось. {probe.reason ? `${sentence(probe.reason)} ` : ""}{listed && "Ниже счетчики, подходящие к адресу сайта."}</Banner>
      ) : (
        <Banner kind="info">{sentence(verdict.reason)}{listed && " Ниже счетчики, подходящие к адресу сайта."}</Banner>
      );
  }
}

/** Сайт подтвержден, а Яндекс не дает читать его данные: один вывод и что сделать в Вебмастере (setup.ts, webmasterReadRefused). */
function RightsReadRefused({ onReconnect }: { onReconnect?: () => void }) {
  const t = webmasterReadRefused();
  return (
    <Banner kind="warn">
      <b>{t.title}.</b>
      <span className="small" style={{ display: "block", marginTop: 4 }}>{t.why}</span>
      <span className="small" style={{ display: "block", marginTop: 8 }}>Что сделать:</span>
      <ol className="small" style={{ margin: "4px 0 0", paddingLeft: 20 }}>
        {t.steps.map((x) => (
          <li key={x}>{x}</li>
        ))}
      </ol>
      {onReconnect ? (
        <span style={{ display: "block", marginTop: 8 }}>
          <span className="small" style={{ display: "block", marginBottom: 8 }}>
            Эта кнопка запросит дополнительное право для статистики Вебмастера.
            Яндекс также разрешит добавлять сайты. Echo AI читает данные, отправляет в Вебмастер карту вашего сайта и просит Яндекс зайти на новые и исправленные страницы.
          </span>
          <button className="btn sm" onClick={onReconnect}>
            Подключить Яндекс заново
          </button>
        </span>
      ) : (
        <span className="small" style={{ display: "block", marginTop: 8 }}>Подключить Яндекс заново может владелец проекта.</span>
      )}
    </Banner>
  );
}

function WebmasterVerdictBanner({ verdict, listed }: { verdict: WebmasterVerdict; listed: boolean }) {
  const guide = webmasterGuide(verdict);
  if (verdict.kind === "verified") return <Banner kind="info">Ваш сайт есть в Вебмастере и подтвержден.</Banner>;
  if (verdict.kind === "unverified")
    return (
      <Banner kind="warn">
        <p>Ваш сайт есть в Вебмастере, но он еще не подтвержден, поэтому читать данные мы не сможем.</p>
        <p>{guide && <Link className="btn sm" to={guideUrl(guide)}>Как подтвердить сайт</Link>}</p>
      </Banner>
    );
  // Списка нет совсем: подсказка уже стоит в блоке списка, второй раз не повторяем.
  if (verdict.kind === "absent" && listed)
    return (
      <Banner kind="info">
        <p>Вашего сайта в Вебмастере на этом аккаунте нет.</p>
        <p>{guide && <Link className="btn sm" to={guideUrl(guide)}>Как добавить сайт и подтвердить его</Link>}</p>
      </Banner>
    );
  return null;
}

/**
 * Шаг «Блог» (поручение владельца 18.12.2026, docs/CONNECT-BLOG.md): один экран «Подключение блога» для любого движка.
 * Адрес, статус, четыре действия и «Проверить подключение»; ответ «где выходят статьи», ключ доступа, блог на поддомене и
 * ручная публикация свернуты внутри экрана. Внизу только навигация мастера.
 */
function AccessStep({ guided, onNext, onSkip, onBack }: { guided: boolean; onNext: () => void; onSkip: () => void; onBack: () => void }) {
  return (
    <>
      <BlogConnect onLater={onSkip} />
      <div className="row">
        <button className="btn primary" onClick={onNext}>
          {guided ? "Дальше" : "Готово"}
        </button>
        <button className="btn ghost" onClick={onBack}>
          {guided ? "Назад" : "К подключениям"}
        </button>
      </div>
    </>
  );
}
