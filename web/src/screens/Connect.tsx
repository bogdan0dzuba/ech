import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useApi } from "../api/context";
import { ApiRequestError } from "../api/types";
import type { DiscoverResponse, Engine, Me, SiteProbe, SourceResult, WebmasterStatus } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { checkSiteUrl, webmasterHostName } from "../domain/url";
import { beginConnect } from "../auth/login";
import { connectErrorText, errorText, githubConnectErrorText, sourceErrorText } from "../errors";
import { type CheckOutcome, WebmasterVerify } from "./WebmasterVerify";
import { RepoAccess } from "./RepoAccess";
import { WordPressAccess } from "./WordPressAccess";
import { engineFromProbe, hostOf, metrikaGuide, metrikaVerdict, type MetrikaVerdict, probeIsFor, webmasterGuide, webmasterVerdict, type WebmasterVerdict } from "../wizard";
import { isOwner } from "../roles";
import { publishingLine, publishKind, setSkipped, useSkipped, type Extras, type ServiceId } from "../connections";
import { BlogCard } from "./BlogCard";
import { BlogPlaceQuestion } from "./BlogPlace";
import { placeExamples, placeFlow, sectionAiTask } from "../blogPlace";
import { CopyForAi } from "./CopyForAi";
import { Connections } from "./Connections";
import { QuickSite } from "./QuickSite";
import { accessGuideFor, ENGINE_LABEL, GUIDE, guideUrl } from "../guides";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, WEBMASTER_RIGHTS, webmasterReadRefused, yandex } from "../setup";
import { google, googleConnectErrorText, googleGrants, googleOffers, googleVisible, gscLabel } from "../google";
import { githubReturnText, googleReturnText, markGithubChoose, returnProvider, RETURN_PARAMS, wizardPath, yandexReturnNotice } from "../connectReturn";
import { GoogleStep, useGoogleDiscover } from "./GoogleAccess";
import { Badge, Banner, ErrorState, fmtDate, LoadingBlock, PageHead, sentence, toast } from "../ui/kit";
import { resourceKind, splitResources, type ResourceFlags } from "../resources";
import { OtherAccount, OthersToggle, ResourceNote, StaleChoice } from "./ResourceParts";
import { Found } from "./Found";
import { getDiscover, isYandexDiscover, putDiscover, withSelected } from "../discoverCache";

const ALL_STEPS = [
  { id: "site", title: "Сайт" },
  { id: "metrika", title: "Метрика" },
  { id: "webmaster", title: "Вебмастер" },
  { id: "google", title: "Google" },
  { id: "access", title: "Доступ" },
  { id: "done", title: "Готово" },
] as const;
type StepId = (typeof ALL_STEPS)[number]["id"];
/** Шага «Google» нет, пока Google не настроен на сервере и не подключен: ни кнопки, ни «скоро». */
const stepsFor = (showGoogle: boolean, otherEngine = false) =>
  ALL_STEPS.filter((s) => s.id !== "google" || showGoogle).map((s) => (s.id === "access" && otherEngine ? { ...s, title: "Статьи" } : s));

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
  const started = useRef(false);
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
  useEffect(() => {
    if (enabled && !started.current) {
      started.current = true;
      run(false);
    }
  }, [enabled, run]);
  const retry = useCallback(() => run(true), [run]);
  return { state, retry };
}

/** Последняя проба сайта: с сервера при открытии мастера (не проверять сайт заново при каждом заходе). */
function useStoredProbe(site: Me["site"]) {
  const api = useApi();
  const [probe, setProbe] = useState<SiteProbe | null>(null);
  const asked = useRef(false);
  useEffect(() => {
    if (!site || asked.current) return;
    asked.current = true;
    api.getProbe().then(
      (p) => p && setProbe(p),
      () => {
        /* нет сохраненной пробы: мастер работает без нее, «нет данных» */
      },
    );
  }, [api, site]);
  return [probe, setProbe] as const;
}

/** Полоса шагов помощника: любой шаг открывается по клику, порядок не обязателен (Issue #437). */
function Stepper({ current, done, skipped, steps, accessKey, onGo }: { current: StepId; done: Set<StepId>; skipped: ReadonlySet<ServiceId>; steps: readonly { id: StepId; title: string }[]; accessKey: ServiceId; onGo: (s: StepId) => void }) {
  const isSkipped = (id: StepId) => skipped.has((id === "access" ? accessKey : id) as ServiceId);
  return (
    <ol className="wiz-steps" aria-label="Шаги подключения">
      {steps.map((s) => (
        <li key={s.id} className={s.id === current ? "cur" : done.has(s.id) ? "done" : isSkipped(s.id) ? "skip" : ""}>
          <button
            type="button"
            className="wiz-step-btn"
            onClick={() => onGo(s.id)}
            aria-current={s.id === current ? "step" : undefined}
            aria-label={`${s.title}${done.has(s.id) ? ", подключено" : isSkipped(s.id) ? ", пропущено" : ""}`}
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
      <h2 id={id} style={{ fontSize: 18 }}>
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
        <StaleChoice key={x.id} what={staleWhat(x)} replacement={split.sole ? { label: replaceLabel(split.sole), onReplace: () => onPick(split.sole!.id) } : null} none={staleNone} />
      ))}
      {split.list.length === 0 ? (
        <Banner kind="info">{noFit}</Banner>
      ) : (
        <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
          <legend className="label" style={{ marginBottom: 8 }}>
            {title}
          </legend>
          {split.list.map((x) => {
            const pickable = resourceKind(x) === "fit" && (canPick?.(x) ?? true);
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
        </fieldset>
      )}
      <OthersToggle items={split.hidden} idOf={(x) => x.id} render={render} />
    </div>
  );
}

/** Не владелец видит состояние, но не меняет: подключение и сайт настраивает владелец клиента. */
export default function Connect() {
  const me = useMe();
  if (!isOwner(me)) {
    return (
      <>
        <PageHead title="Подключения" />
        <Banner kind="info">Подключение Яндекса{googleVisible(me) ? ", Google" : ""} и сайта настраивает владелец вашего клиента. Вам доступны остальные разделы.</Banner>
        <section className="card stack">
          <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
            <li>Сайт: {me.site ? me.site.url : "нет данных"}</li>
            <li>Метрика: {me.site?.metrika_counter_id ? `счетчик ${me.site.metrika_counter_id}` : "не подключена"}</li>
            <li style={{ overflowWrap: "anywhere" }}>Вебмастер: {me.site?.webmaster_host_id ? (webmasterHostName(me.site.webmaster_host_id) ?? "сайт выбран") : "не подключен"}</li>
            {googleVisible(me) && <GoogleLines me={me} />}
          </ul>
        </section>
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
    const where = wizard ? "wizard" : "home";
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
    </>
  );
}

/** Строки про Google в итогах: что выбрано, без догадок. Подключенность Google и выбор показываем раздельно по сервисам. */
function GoogleLines({ me }: { me: Me }) {
  const g = google(me);
  const on = g?.status === "connected" || g?.status === "action_required" || g?.status === "error";
  const site = me.site;
  // Выбор сервиса, право на который снято, не считаем подключенным (как в карточке «Подключений»).
  const { gsc, ga4 } = googleGrants(g);
  const gscNote = site?.gsc_site_url && gsc === false ? `сайт ${gscLabel(site.gsc_site_url).title} выбран, но доступ не выдан` : site?.gsc_site_url ? `сайт ${gscLabel(site.gsc_site_url).title}` : "сайт не выбран";
  const ga4Note = site?.ga4_property_id && ga4 === false ? `ресурс №${site.ga4_property_id} выбран, но доступ не выдан` : site?.ga4_property_id ? `ресурс №${site.ga4_property_id}` : "не подключен (по желанию, только с вашего согласия)";
  return (
    <>
      <li>Search Console: {on ? gscNote : "не подключен"}</li>
      <li>GA4: {on ? ga4Note : "не подключен"}</li>
    </>
  );
}

function ConnectWizard({ notice }: { notice: { ok: boolean; text: string } | null }) {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const showGoogle = googleVisible(me);
  // Сайт не на WordPress и не из репозитория: шаг «Доступ» это «Как будут выходить статьи», пометка пропуска у него «blog» (Issue #567).
  const otherEngine = Boolean(me.site) && publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept) === "blog";
  const steps = stepsFor(showGoogle, otherEngine);
  const asked = params.get("step") as StepId | null;
  const step: StepId = asked && steps.some((s) => s.id === asked) ? asked : "site";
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

  const ya = yandex(me);
  const yaOk = ya?.status === "connected";
  const { state: disc, retry } = useDiscover(Boolean(me.site) && yaOk && (step === "metrika" || step === "webmaster"), `${me.client.id}|${ya?.updated_at ?? ""}|${me.site?.url ?? ""}`, me.site);
  const googleDiscover = useGoogleDiscover(Boolean(me.site) && showGoogle && step === "google" && google(me)?.status === "connected", me.site ? hostOf(me.site.url) : null);

  const [url, setUrl] = useState(me.site?.url ?? "");
  const [engine, setEngine] = useState<Engine | null>(me.site?.engine ?? null);
  const [urlError, setUrlError] = useState<string | null>(null);
  const [counter, setCounter] = useState<string | null>(me.site?.metrika_counter_id ?? null);
  const [host, setHost] = useState<string | null>(me.site?.webmaster_host_id ?? null);
  // Итог последнего «Проверить права»: остается на экране, даже когда блок проверки пропал (Issue #454).
  const [rightsCheck, setRightsCheck] = useState<CheckOutcome | null>(null);
  // Что сервер знает о подтверждении сайта (из блока проверки): «подтвержден, но не читается» говорим только про подтвержденный.
  const [wmStatus, setWmStatus] = useState<WebmasterStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [probe, setProbe] = useStoredProbe(me.site);
  const [probeBusy, setProbeBusy] = useState(false);
  const [probeNote, setProbeNote] = useState<{ host: string; text: string } | null>(null);
  const [manualEngine, setManualEngine] = useState(false);

  // Проверка сайта (Issue #110): движок определяется по коду главной, вопрос про движок остается, только если не определился.
  const typed = checkSiteUrl(url);
  const probeForUrl = typed.ok && probeIsFor(probe, typed.url) ? probe : null;
  const detected = engineFromProbe(probeForUrl);
  const savedSame = Boolean(me.site) && typed.ok && hostOf(me.site!.url) === hostOf(typed.url);
  const noteForUrl = typed.ok && probeNote && probeNote.host === hostOf(typed.url) ? probeNote.text : null;
  const choosing = Boolean(probeForUrl) || noteForUrl !== null || savedSame;
  const showEngines = choosing && (!detected || manualEngine);
  const engineValue: Engine | null = detected && !manualEngine ? detected : engine;

  const done = new Set<StepId>();
  if (me.site) done.add("site");
  if (me.site?.metrika_counter_id) done.add("metrika");
  if (me.site?.webmaster_host_id) done.add("webmaster");
  const grants = googleGrants(google(me));
  if ((me.site?.gsc_site_url && grants.gsc !== false) || (me.site?.ga4_property_id && grants.ga4 !== false)) done.add("google");

  async function save(next: { url?: string; engine?: Engine; counter?: string | null; host?: string | null }, to: StepId) {
    setBusy(true);
    setSaveError(null);
    try {
      await api.saveSite({
        url: next.url ?? me.site?.url ?? "",
        engine: next.engine ?? me.site?.engine ?? "unknown",
        metrika_counter_id: next.counter !== undefined ? next.counter : (me.site?.metrika_counter_id ?? null),
        webmaster_host_id: next.host !== undefined ? next.host : (me.site?.webmaster_host_id ?? null),
      });
      await refresh();
      if (next.counter) setSkipped(me.client.id, "metrika", false);
      if (next.host) setSkipped(me.client.id, "webmaster", false);
      advance(to);
    } catch (e) {
      setSaveError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function runProbe(address: string) {
    const host = hostOf(address);
    setProbeBusy(true);
    setProbeNote(null);
    setManualEngine(false);
    setSaveError(null);
    try {
      setProbe(await api.probeSite(address));
    } catch (e) {
      let last: SiteProbe | null = null;
      if (e instanceof ApiRequestError && e.code === "rate_limited") last = await api.getProbe().catch(() => null);
      if (probeIsFor(last, address)) setProbe(last);
      else
        setProbeNote({
          host,
          text:
            e instanceof ApiRequestError && e.code === "rate_limited"
              ? "Проверку сайта можно запускать раз в полминуты. Выберите движок сами или повторите через минуту."
              : "Проверка сайта сейчас недоступна. Выберите движок сами: на остальные шаги это не влияет.",
        });
    } finally {
      setProbeBusy(false);
    }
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

  const afterWebmaster: StepId = showGoogle ? "google" : "access";
  const siteHost = me.site ? hostOf(me.site.url) : "";
  const siteProbe = me.site && probeIsFor(probe, me.site.url) ? probe : null;
  const metrikaRes = disc.status === "ready" ? disc.data.metrika : null;
  const mv = metrikaVerdict(siteProbe, metrikaRes, siteHost);
  const wv = webmasterVerdict(disc.status === "ready" ? disc.data.webmaster : null, siteHost);
  // Последняя проверка или сбор не подтвердили права на сайт (Issue #454): кнопка «Проверить права» нужна, даже если в списке сайт отмечен подтвержденным.
  const rights = me.site?.webmaster_rights;
  const rightsProblem = rights && rights !== "ok" ? rights : null;
  // Один вывод на экране: плашка о правах главнее общего «сайт подтвержден»; если «не подтвержден» уже сказано плашкой списка, не повторяем.
  const confirmed = wmStatus !== null && wmStatus.state !== "not_started" && wmStatus.state !== "failed";
  const rightsRead = rightsProblem === "needs_confirm" && wv.kind === "verified" && confirmed;
  const rightsSaid = rightsProblem === "needs_confirm" && (wv.kind === "unverified" || wv.kind === "absent");
  const showVerify = Boolean(me.site) && (Boolean(rightsProblem) || (disc.status === "ready" && (wv.kind === "absent" || wv.kind === "unverified")));
  // Выбирается заранее только единственный подходящий и ничем не занятый (Issue #494); сохранение только по кнопке «Все верно».
  const savedCounter = me.site?.metrika_counter_id ?? null;
  const savedHost = me.site?.webmaster_host_id ?? null;
  const counterSplit = metrikaRes?.status === "ok" ? splitResources(metrikaRes.items, (x) => x.id === savedCounter) : null;
  const webmasterRes = disc.status === "ready" ? disc.data.webmaster : null;
  const hostSplit = webmasterRes?.status === "ok" ? splitResources(webmasterRes.items, (x) => x.id === savedHost, (x) => x.verified) : null;
  // Из нескольких подходящих заранее берем тот, что нашли в коде сайта.
  const foundInCode = mv.kind === "match" ? counterSplit?.pickable.find((x) => x.id === mv.counterId)?.id : undefined;
  const counterValue = counter ?? counterSplit?.sole?.id ?? foundInCode ?? null;
  const hostValue = host ?? hostSplit?.sole?.id ?? null;
  // Сохраненный раньше выбор, не относящийся к сайту, повторно не сохраняем: сначала замена.
  const counterStale = counterValue !== null && Boolean(counterSplit?.stale.some((x) => x.id === counterValue));
  const hostStale = hostValue !== null && Boolean(hostSplit?.stale.some((x) => x.id === hostValue));
  // Подходящего нет (список пуст или в нем только чужое): возможно, вошли не в тот аккаунт (Issue #578). Сбой поиска сюда не относится.
  const metrikaNoFit = yaOk && (metrikaRes?.status === "none" || (metrikaRes?.status === "ok" && counterSplit !== null && counterSplit.pickable.length === 0 && counterSplit.stale.length === 0));
  const webmasterNoFit = yaOk && (webmasterRes?.status === "none" || (webmasterRes?.status === "ok" && hostSplit !== null && hostSplit.pickable.length === 0 && hostSplit.stale.length === 0 && wv.kind !== "unverified"));
  const counterAuto = counter === null && counterValue !== null && counterValue === counterSplit?.sole?.id;
  const hostAuto = host === null && hostValue !== null && hostValue === hostSplit?.sole?.id;

  return (
    <>
      <PageHead title="Подключения" sub={"Основные пароли мы не просим. Доступ к Яндексу" + (showGoogle ? " и Google" : "") + " только на чтение."}>
        <Link className="btn ghost" to="/connect">
          Все подключения
        </Link>
      </PageHead>
      {notice && <Banner kind={notice.ok ? "info" : "crit"}>{notice.text}</Banner>}
      <div className="wizard">
        {guided && <Stepper current={step} done={done} skipped={skipped} steps={steps} accessKey={otherEngine ? "blog" : "access"} onGo={go} />}

        {!yaOk && (step === "metrika" || step === "webmaster") && (
          <Banner kind="warn">
            Доступ к Яндексу сейчас не действует ({ya ? (ya.status === "revoked" ? "отозван" : "нужно действие или ошибка") : "не подключен"}).{" "}
            <button className="btn sm" style={{ marginLeft: 6 }} onClick={() => void beginConnect(api, back).catch((e) => setSaveError(errorText(e)))}>
              Подключить Яндекс
            </button>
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
            <h2 id="s1" style={{ fontSize: 18 }}>
              Ваш сайт
            </h2>
            <div className="field">
              <label htmlFor="site-url">Адрес сайта</label>
              <input id="site-url" className={`input ${urlError ? "invalid" : ""}`} inputMode="url" autoComplete="url" placeholder="company.ru" value={url} onChange={(e) => setUrl(e.target.value)} aria-invalid={Boolean(urlError)} aria-describedby={urlError ? "site-err" : undefined} />
            </div>
            {probeBusy && (
              <div role="status">
                <LoadingBlock rows={1} label="Смотрим ваш сайт: движок и счетчик Метрики. Это до полуминуты" />
              </div>
            )}
            {!probeBusy && probeForUrl && probeForUrl.status === "ok" && detected && !manualEngine && (
              <Banner kind="info">
                Определили по коду сайта: <b>{ENGINE_LABEL[detected]}</b>
                {probeForUrl.checked_at ? ` (проверено ${fmtDate(probeForUrl.checked_at)})` : ""}.{" "}
                <button type="button" className="btn sm ghost" onClick={() => setManualEngine(true)}>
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
            {!probeBusy && probeForUrl && (probeForUrl.status === "ok" || probeForUrl.domain || probeForUrl.blog) && <Found probe={probeForUrl} />}
            {showEngines && !probeBusy && (
              <>
                <fieldset className="pick" style={{ border: 0, padding: 0, margin: 0 }}>
                  <legend className="label" style={{ marginBottom: 8 }}>
                    На чем сделан сайт
                  </legend>
                  {ENGINES.map((en) => (
                    <label key={en}>
                      <input type="radio" name="engine" checked={engineValue === en} onChange={() => { setEngine(en); setManualEngine(true); }} />
                      <span>
                        {ENGINE_LABEL[en]}
                        {en === "unknown" && <span className="sub"> · подскажем, как узнать</span>}
                        {en === "static" && <span className="sub"> · Astro, Hugo, Next.js и другие генераторы</span>}
                      </span>
                    </label>
                  ))}
                </fieldset>
              </>
            )}
            {!choosing && !probeBusy && <p className="hint">Движок и счетчик Метрики определим сами. Вход на сайт и пароли для этого не нужны.</p>}
            {urlError && (
              <p id="site-err" className="error-text" role="alert">
                {urlError}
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
            <h2 id="s2" style={{ fontSize: 18 }}>
              Яндекс Метрика
            </h2>
            {disc.status === "loading" && <LoadingBlock rows={2} label="Ищем счетчики на вашем аккаунте" />}
            {disc.status === "failed" && <ErrorState title="Не удалось найти счетчики" hint={disc.message} onRetry={retry} />}
            {disc.status === "ready" && (
              <>
                {disc.staleNote && <Banner kind="info">{disc.staleNote}</Banner>}
                <MetrikaVerdictBanner verdict={mv} probe={siteProbe} />
                <ResourceBlock
                  result={disc.data.metrika}
                  title="Счетчики на вашем аккаунте"
                  none={
                    mv.kind === "foreign" ? (
                      // Что счетчик стоит на сайте, но не на этом аккаунте, уже сказано в плашке выше.
                      <>Счетчиков на этом Яндекс-аккаунте нет.</>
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
                  render={(c) => (
                    <>
                      <b>{c.name}</b> <span className="mono xs muted">№ {c.id}</span>
                      <div className="sub">{c.site}</div>
                      {resourceKind(c) !== "foreign" && (c.fits === true || c.suggested || (siteHost !== "" && hostOf(c.site) === siteHost)) && <Badge tone="ok">Совпадает с вашим сайтом</Badge>}
                    </>
                  )}
                />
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
              <button className="btn primary" disabled={busy || !counterValue || counterStale} onClick={() => void save({ counter: counterValue }, "webmaster")}>
                {busy ? "Сохраняем…" : counterAuto ? "Все верно" : guided ? "Дальше" : "Сохранить"}
              </button>
              <button className="btn ghost" onClick={() => skip("metrika", "webmaster")}>
                Пропустить, подключу позже
              </button>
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
            <h2 id="s3" style={{ fontSize: 18 }}>
              Яндекс Вебмастер
            </h2>
            {!rightsRead && me.membership_role === "owner" && me.site.webmaster_host_id && !ya?.scopes.includes("webmaster:verify") && (
              <div className="stack">
                <p className="small" style={{ margin: 0 }}>
                  Для статистики поиска и индексации нужно дополнительное разрешение Яндекса.
                  Оно также позволяет добавлять сайты. При подключении Echo AI только читает данные
                  и не отправляет карту сайта. Выберите тот же аккаунт Яндекса, что и для Метрики.
                </p>
                <button className="btn sm" disabled={busy}
                  onClick={() => void beginConnect(api, back, "statistics").catch((e) => setSaveError(errorText(e)))}>
                  Разрешить доступ к статистике Вебмастера
                </button>
              </div>
            )}
            {rightsRead && <RightsReadRefused onReconnect={me.membership_role === "owner" ? () => void beginConnect(api, back, "statistics").catch((e) => setSaveError(errorText(e))) : undefined} />}
            {rightsProblem && !rightsRead && !rightsSaid && <Banner kind="warn">{WEBMASTER_RIGHTS[rightsProblem].what}. Проверить права можно кнопкой ниже.</Banner>}
            {disc.status === "loading" && <LoadingBlock rows={2} label="Ищем сайты в Вебмастере" />}
            {disc.status === "failed" && <ErrorState title="Не удалось найти сайты" hint={disc.message} onRetry={retry} />}
            {disc.status === "ready" && (
              <>
                {disc.staleNote && <Banner kind="info">{disc.staleNote}</Banner>}
                {(!rightsProblem || rightsSaid) && <WebmasterVerdictBanner verdict={wv} listed={disc.data.webmaster.status === "ok"} />}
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
                  render={(h) => (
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
                  )}
                />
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
            {showVerify && (
              <WebmasterVerify
                primary={Boolean(rightsProblem)}
                onChecked={setRightsCheck}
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
              <button className={rightsProblem ? "btn" : "btn primary"} disabled={busy || !hostValue || hostStale} onClick={() => void save({ host: hostValue }, afterWebmaster)}>
                {busy ? "Сохраняем…" : hostAuto ? "Все верно" : guided ? "Дальше" : "Сохранить"}
              </button>
              <button className="btn ghost" onClick={() => skip("webmaster", afterWebmaster)}>
                Пропустить, подключу позже
              </button>
              <button className="btn ghost" onClick={() => (guided ? go("metrika") : leave())}>
                {guided ? "Назад" : "К подключениям"}
              </button>
            </div>
          </section>
        )}

        {step === "google" && showGoogle && !me.site && <NeedSite id="s-g" title="Google: Search Console и GA4" skippable onSkip={() => skip("google", "access")} onBack={leave} />}
        {step === "google" && showGoogle && me.site && (
          <GoogleStep
            key={hostOf(me.site.url)}
            discover={googleDiscover}
            guided={guided}
            back={back}
            onNext={(saved) => advance("access", saved ? "Сохранено" : "Ничего не изменилось")}
            onSkip={() => skip("google", "access")}
            onBack={() => (guided ? go("webmaster") : leave())}
          />
        )}

        {step === "access" && !me.site && <NeedSite id="s4" title="Доступ к сайту для публикации" skippable onSkip={() => skip("access", "done")} onBack={leave} />}
        {step === "access" && me.site && (
          <AccessStep
            engine={me.site.engine}
            guided={guided}
            onNext={() => advance("done", "Готово")}
            onSkip={() => skip(publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept) === "blog" ? "blog" : "access", "done")}
            onBack={() => (guided ? go(afterWebmaster === "google" ? "google" : "webmaster") : leave())}
          />
        )}

        {step === "done" && (
          <section className="card stack" aria-labelledby="s5">
            <h2 id="s5" style={{ fontSize: 18 }}>
              Подключение сохранено
            </h2>
            <ul className="stack small" style={{ margin: 0, paddingLeft: 18 }}>
              <li>Сайт: {me.site ? me.site.url : "нет данных"}</li>
              <li>Метрика: {me.site?.metrika_counter_id ? `счетчик ${me.site.metrika_counter_id}` : skipped.has("metrika") ? "пропущена, можно подключить позже" : "не подключена"}</li>
              <li style={{ overflowWrap: "anywhere" }}>Вебмастер: {me.site?.webmaster_host_id ? (webmasterHostName(me.site.webmaster_host_id) ?? "сайт выбран") : skipped.has("webmaster") ? "пропущен, можно подключить позже" : "не подключен"}</li>
              {showGoogle && <GoogleLines me={me} />}
              <li>{publishing}</li>
            </ul>
            <div className="row">
              <button
                className="btn primary"
                onClick={() => {
                  toast("Дальше: бриф о компании");
                  nav("/brief");
                }}
              >
                Заполнить бриф
              </button>
              <Link className="btn ghost" to="/connect">
                Все подключения
              </Link>
              <Link className="btn ghost" to="/">
                На обзор
              </Link>
            </div>
          </section>
        )}
      </div>
    </>
  );
}

const ago = (p: SiteProbe | null) => (p?.checked_at ? ` Проверено ${fmtDate(p.checked_at)}.` : "");

/** Результат пробы сайта рядом со списком счетчиков аккаунта: четыре случая из Issue #110, нет данных не равно «нет счетчика». */
function MetrikaVerdictBanner({ verdict, probe }: { verdict: MetrikaVerdict; probe: SiteProbe | null }) {
  const guide = metrikaGuide(verdict);
  const link = (text: string) => guide && <Link className="btn sm" to={guideUrl(guide.id, { counter: guide.counter })}>{text}</Link>;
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
            Нашли на вашем сайте счетчик № <b>{verdict.counterId}</b>, но на вашем Яндекс-аккаунте его нет. Скорее всего он заведен на другом аккаунте.{ago(probe)}
          </p>
          <p>{link("Что делать")}</p>
        </Banner>
      );
    case "found_unchecked":
      return (
        <Banner kind="info">
          На вашем сайте стоит счетчик № <b>{verdict.counterId}</b>. Есть ли он на вашем аккаунте, проверить не удалось: нет данных. Ниже счетчики, подходящие к адресу вашего сайта; можно повторить поиск.{ago(probe)}
        </Banner>
      );
    case "not_found":
      return (
        <Banner kind="info">
          <p>
            В коде главной страницы счетчик не найден.
            {verdict.accountCounterId ? ` На вашем аккаунте есть счетчик № ${verdict.accountCounterId} для этого сайта: возможно, код на сайт не поставлен.` : ""} Если счетчик подключен через тег-менеджер или подгружается скриптом, так мы его не увидим.{ago(probe)}
          </p>
          <p>{link(verdict.accountCounterId ? "Как поставить код счетчика" : "Как создать и поставить счетчик")}</p>
        </Banner>
      );
    default:
      // Сайт прочитан, но счетчика в коде не видно: это не «сайт проверить не удалось» (Issue #578).
      return probe && probe.status !== "ok" ? (
        <Banner kind="info">Сайт проверить не удалось. {probe.reason ? `${sentence(probe.reason)} ` : ""}Ниже счетчики, подходящие к адресу сайта.</Banner>
      ) : (
        <Banner kind="info">{sentence(verdict.reason)} Ниже счетчики, подходящие к адресу сайта.</Banner>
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
            Яндекс также разрешит добавлять сайты. При подключении Echo AI только читает данные и не отправляет карту сайта.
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

/** «для Тильды», «на Битриксе»: падежи для текста шага «Доступ». Другие движки без названия. */
const FOR_ENGINE: Partial<Record<Engine, { gen: string; prep: string }>> = {
  wordpress: { gen: "WordPress", prep: "WordPress" },
  tilda: { gen: "Тильды", prep: "Тильде" },
  bitrix: { gen: "Битрикса", prep: "Битриксе" },
};

function AccessStep({ engine, guided, onNext, onSkip, onBack }: { engine: Engine | null; guided: boolean; onNext: () => void; onSkip: () => void; onBack: () => void }) {
  const guide = engine ? accessGuideFor(engine) : null;
  if (engine !== "wordpress") return <PublishStep engine={engine} guided={guided} onNext={onNext} onSkip={onSkip} onBack={onBack} />;
  return (
    <section className="card stack" aria-labelledby="s4">
      <h2 id="s4" style={{ fontSize: 18 }}>
        Доступ к сайту для публикации
      </h2>
      <p className="muted">
        Чтобы публиковать утвержденные вами статьи, нам нужен доступ к блогу сайта. Для WordPress вы выдаете отдельный пароль приложения, он хранится у нас в зашифрованном виде.
      </p>
      <p className="small">
        Движок вашего сайта: <b>{ENGINE_LABEL.wordpress}</b>. Если это не так, исправьте на первом шаге.
      </p>
      {guide && (
        <p>
          <Link className="btn" to={guideUrl(guide)}>
            Инструкция для WordPress
          </Link>
        </p>
      )}
      <WordPressAccess />
      <RepoAccess hideWhenNone />
      <div className="row">
        <button className="btn primary" onClick={onNext}>
          {guided ? "Понятно, дальше" : "Понятно"}
        </button>
        <button className="btn ghost" onClick={onSkip}>
          Пропустить, подключу позже
        </button>
        <button className="btn ghost" onClick={onBack}>
          {guided ? "Назад" : "К подключениям"}
        </button>
      </div>
    </section>
  );
}

/**
 * Шаг «Доступ» у сайта не на WordPress («Как будут выходить статьи», Issue #567, решение 768). Сначала вопрос «Где будут
 * выходить статьи?», шаги только по ответу: раздел сайта из репозитория GitHub (запрос на слияние, решение 131), раздел
 * сайта, куда сами мы класть статьи пока не умеем (публикует клиент, решение 94), или блог на поддомене, который ведем мы
 * (записи домена). Поддомен и записи домена не показываются, пока клиент не выбрал поддомен или «блога пока нет».
 */
function PublishStep({ engine, guided, onNext, onSkip, onBack }: { engine: Engine | null; guided: boolean; onNext: () => void; onSkip: () => void; onBack: () => void }) {
  const me = useMe();
  const site = me.site;
  const flow = placeFlow(engine, site?.blog_place, site?.repo_kept);
  const name = engine ? FOR_ENGINE[engine] : undefined;
  const label = engine ? ENGINE_LABEL[engine] : null;
  // Инструкция про блог на поддомене нужна только тем, кто его выбрал; для «не знаю» отдельной нет, ведем в общую.
  const guide = flow === "blog" ? ((engine ? accessGuideFor(engine) : null) ?? GUIDE.blogSubdomain) : null;
  const blogUrl = site?.blog_place === "path" ? site.blog_url : null;
  return (
    <>
      <section className="card stack" aria-labelledby="s4">
        <h2 id="s4" style={{ fontSize: 18 }}>
          Как будут выходить статьи
        </h2>
        <p className="muted">Мы не заходим в сайт и пароли у вас не просим. Статьи выходят только после вашего согласования.</p>
        <BlogPlaceQuestion />
        {engine && engine !== "unknown" && (
          <p className="small">
            Движок вашего сайта: <b>{ENGINE_LABEL[engine]}</b>. Если это не так, исправьте на первом шаге.
          </p>
        )}
        {engine === "unknown" && <p className="small">Вы не знаете, на чем сделан сайт: это не мешает. Если узнаете, поправьте движок на первом шаге.</p>}
        {guide && (
          <p>
            <Link className="btn" to={guideUrl(guide)}>
              {name ? `Инструкция для ${name.gen}` : "Инструкция: блог на поддомене"}
            </Link>
          </p>
        )}
      </section>
      {flow === "repo" && (
        <>
          <section className="card stack" aria-label="Статьи через репозиторий">
            <p className="muted" style={{ margin: 0 }}>
              Ваш сайт собирается из репозитория на GitHub: статья приходит в ваш репозиторий запросом на слияние (pull request){blogUrl ? <> в раздел <b>{blogUrl}</b></> : null}, сливаете его вы, сайт выкладывается вашей сборкой, а мы проверяем, что страница появилась. Для этого нужен токен GitHub на один репозиторий, он хранится у нас в зашифрованном виде.
            </p>
          </section>
          <RepoAccess />
        </>
      )}
      {flow === "manual" && blogUrl && me.site?.tilda_connected && (
        <section className="card stack" aria-label="Статьи в блоге на Тильде">
          <p className="muted" style={{ margin: 0 }}>Статьи будут выходить в блоге <b>{blogUrl}</b> на Тильде: их ставим мы со своей учетки, вам ставить статьи самим не нужно.</p>
        </section>
      )}
      {/* «Другое» и «Не знаю» в скобках ничего не говорят о сайте: движок называем, только если он известен (Тильда, Битрикс) */}
      {flow === "manual" && blogUrl && !me.site?.tilda_connected && <ManualSection blogUrl={blogUrl} engineLabel={engine === "tilda" || engine === "bitrix" ? label : null} />}
      {/* ответ «раздел сайта» при включенном блоге на поддомене: блог виден и выключаем, публикатор ждет (решение 768) */}
      {site?.blog_place === "path" && <BlogCard onlyIfEnabled />}
      {flow === "blog" && (
        <>
          {site?.blog_place === "none" && (
            <section className="card stack" aria-label="Блога нет">
              <p className="muted" style={{ margin: 0 }}>
                Блога нет, это не мешает: мы ведем блог для вас на поддомене вашего домена, например <b>{placeExamples(site?.url).subdomain}</b>. От вас одна запись домена, ниже готовое задание. Если позже появится раздел на сайте, поменяйте ответ.
              </p>
            </section>
          )}
          <BlogCard />
        </>
      )}
      {/* остаток доступа к репозиторию после смены движка или ответа виден и отключаем (решение 736) */}
      {flow !== "repo" && <RepoAccess hideWhenNone />}
      <section className="card stack" aria-label="Дальше">
        <div className="row">
          <button className="btn primary" onClick={onNext}>
            {guided ? "Дальше" : "Готово"}
          </button>
          <button className="btn ghost" onClick={onSkip}>
            Пропустить, подключу позже
          </button>
          <button className="btn ghost" onClick={onBack}>
            {guided ? "Назад" : "К подключениям"}
          </button>
        </div>
        <p className="small muted">
          {flow === "ask"
            ? "Пока вы не ответили, где выходят статьи, мы ничего не настраиваем. Ответить можно позже, на экране «Подключения»."
            : flow === "manual"
              ? me.site?.tilda_connected
                ? "Статьи готовятся и согласуются в кабинете, в блог на Тильде их ставим мы."
                : "Статьи готовятся и согласуются в кабинете, на сайт их ставите вы."
              : flow === "repo"
                ? "Пока доступ не выдан, статьи на сайт не выйдут. Выдать его можно позже, на экране «Подключения»."
                : "Пока блог не подключен, статьи в вашем блоге не выйдут. Подключить его можно позже, на экране «Подключения»."}
        </p>
      </section>
    </>
  );
}

/**
 * Раздел основного сайта, куда сами класть статьи мы пока не умеем (Тильда, Битрикс, другое, «не знаю»): честно говорим,
 * что публикует клиент (решение 94), даем задание для ИИ про размещение в разделе и путь для сайта из GitHub. Записей домена нет.
 */
function ManualSection({ blogUrl, engineLabel }: { blogUrl: string; engineLabel: string | null }) {
  const api = useApi();
  const me = useMe();
  const { refresh } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const owner = isOwner(me);
  async function toStatic() {
    const site = me.site;
    if (!site) return;
    setBusy(true);
    setError(null);
    try {
      await api.saveSite({ url: site.url, engine: "static", metrika_counter_id: site.metrika_counter_id, webmaster_host_id: site.webmaster_host_id });
      await refresh();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="card stack" aria-label="Статьи в разделе сайта">
      <p className="muted" style={{ margin: 0 }}>
        Статьи будут выходить в разделе <b>{blogUrl}</b>. Сами класть их в раздел сайта{engineLabel ? ` (${engineLabel})` : ""} мы пока не умеем: статья готовится и согласуется в кабинете, на сайт ее ставите вы или ваш помощник (в карточке статьи, блок «Публикация статьи») и указываете там адрес страницы: мы сверяем, что он на вашем сайте, и отмечаем статью вышедшей. Записи домена не нужны.
      </p>
      <CopyForAi text={sectionAiTask(blogUrl, engineLabel)}>
        Объяснит, как поставить утвержденную статью в раздел {blogUrl} и вернуть адрес в кабинет. Паролей в задании нет.
      </CopyForAi>
      {owner && (
        <div className="stack" style={{ gap: 6 }}>
          <p className="small" style={{ margin: 0 }}>
            Если вы или ваш помощник знаете, что сайт собирается из репозитория на GitHub генератором Astro, статьи будут приходить в этот раздел запросом на слияние, ставить их руками не придется. Если не знаете или генератор другой (Hugo, Next.js и прочие), этот вариант пропустите: другие генераторы мы пока не поддерживаем, статьи ставите вы.
          </p>
          <p style={{ margin: 0 }}>
            <button type="button" className="btn sm" onClick={() => void toStatic()} disabled={busy}>
              {busy ? "Сохраняем…" : "Да, сайт из репозитория GitHub"}
            </button>
          </p>
          {error && (
            <p className="error-text" role="alert" style={{ margin: 0 }}>
              {error}
            </p>
          )}
        </div>
      )}
    </section>
  );
}
