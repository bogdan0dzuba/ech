import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ConnectionDays } from "./ConnectionDays";
import { Link, useLocation } from "react-router-dom";
import { ACCESS_INVITE_PATH } from "../accessLink";
import { useApi } from "../api/context";
import type { GoogleSiteAdd, Me, SiteSetup } from "../api/types";
import { beginConnect } from "../auth/login";
import { CONNECTIONS_PATH } from "../connectReturn";
import { useMe, useSession } from "../auth/session";
import { badgeOf, connectionsSummary, publishKind, type ConnState, type Loadable, type ServiceId, serviceViews, type ServiceView, setSkipped, STATE_LABEL, useSkipped, yandexRow } from "../connections";
import { errorText } from "../errors";
import { expectedButHost, expectedSite, isSiteChanged } from "../expectedSite";
import { google, googleVisible } from "../google";
import { isOwner, isTeam } from "../roles";
import { EMAIL_USER_YANDEX_HINT, needsYandexHint, yandex } from "../setup";
import { Banner, PageHead, type Tone, toast } from "../ui/kit";
import { CONNECTION_STATUS } from "../ui/status";
import { QuickSite } from "./QuickSite";
import AccessInvite from "./AccessInvite";
import { GoogleSiteCard } from "./GoogleSiteCard";
import { SiteSetupCard } from "./SiteSetupCard";
import { setupMatters } from "../setupLead";
import { onSetupChanged } from "../siteSetup";
import type { ChannelState } from "./channelState";
import { GoogleAiNote } from "./GoogleAiNote";
import { isStaff, useNextStep } from "./nextStep";
import { NowStep } from "./NowStep";
import { ReportGroup, reportGroupShown } from "./ReportGroup";
import { TelegramAccess } from "./TelegramAccess";
import { DzenAccess } from "./DzenAccess";
import { ThreadsAccess } from "./ThreadsAccess";
import { VkAccess } from "./VkAccess";
import "./connections-screen.css";

/**
 * Ответ сервера для карточки: загружается, не получен или готов. Сбой не прячет остальные карточки.
 * Ответ относится к сайту и месту статей (publishScope). Сайт сменился или источник стал другим: прежний ответ, в том числе поздний,
 * не показываем и спрашиваем заново (№1206).
 */
export function useLoadable<T>(load: () => Promise<T>, enabled: boolean): Loadable<T> & { retry: () => void } {
  const of = publishScope(useMe());
  const [n, setN] = useState(0);
  const run = `${enabled}|${n}|${of}`;
  const [got, setGot] = useState<{ run: string; state: Loadable<T> } | null>(null);
  const fn = useRef(load);
  fn.current = load;
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    const set = (state: Loadable<T>) => alive && setGot({ run, state });
    // Сбой до ответа (исключение при вызове) тоже «нет данных», а не падение экрана.
    new Promise<T>((resolve) => resolve(fn.current())).then(
      (data) => set({ status: "ready", data }),
      () => set({ status: "failed" }),
    );
    return () => {
      alive = false;
      setGot(null);
    };
  }, [enabled, run]);
  const state: Loadable<T> = got?.run === run ? got.state : { status: "loading" };
  // Повтор после сбоя: снова «загружаем», затем ответ или снова «нет данных».
  return { ...state, retry: () => setN((x) => x + 1) } as Loadable<T> & { retry: () => void };
}

/** К какому сайту и месту статей относятся ответы о доступе и блоге. */
function publishScope(me: Me): string {
  const s = me.site;
  return JSON.stringify([me.client.id, s?.url, s?.engine, s?.blog_place, s?.blog_url]);
}

/** Куда ведет основная кнопка карточки: сервис открывается напрямую, без прохода по остальным. */
const TARGET: Record<ServiceId, string> = {
  site: "/connect?step=site",
  metrika: "/connect?step=metrika",
  webmaster: "/connect?step=webmaster",
  google: "/connect?step=google",
  access: "/connect?step=access",
  blog: "/connect?step=access", // тот же шаг «Доступ»: у не-WordPress он показывает блог
};

function primaryLabel(v: ServiceView): string {
  if (v.id === "site") return v.state === "connected" ? "Изменить" : "Указать сайт";
  if (v.lead) return v.lead.label;
  switch (v.state) {
    case "connected":
    case "configured":
      return "Изменить";
    case "in_progress":
      return "Продолжить";
    case "action_required":
      return "Исправить";
    case "error":
    case "no_data":
    case "loading":
      return "Открыть";
    default:
      return "Подключить";
  }
}

/** Куда вернуть фокус после действия: кнопка «⋯», кнопка подтверждения или заголовок строки. */
type FocusReq = { id: ServiceId | "yandex"; act: "more" | "confirm" | "heading" };

/** Строка списка: сервис из serviceViews или доступ к Яндексу, который строится из me.connections. */
interface RowModel {
  id: ServiceId | "yandex";
  title: string;
  about: string;
  state: ConnState;
  note: string;
  badge: { label: string; tone?: Tone };
  v?: ServiceView;
}

const CHECK = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M5 12l5 5L20 7" />
  </svg>
);
const BANG = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 6v8M12 18h.01" />
  </svg>
);
const DOTS = (
  <svg className="ico" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
    <circle cx="5" cy="12" r="1.6" />
    <circle cx="12" cy="12" r="1.6" />
    <circle cx="19" cy="12" r="1.6" />
  </svg>
);

const YANDEX_ABOUT = "Один доступ на Метрику и Вебмастер. Мы читаем данные, отправляем в Вебмастер карту сайта и просим Яндекс зайти на новые и исправленные страницы, а меняем только то, что вы разрешили в «Настройке сайта». Отозвать можно в «Настройках».";

/**
 * Экран «Подключения» (Issue #437, решение 101): список шагов и есть мастер. Одна строка на сервис, текущий шаг раскрыт
 * (первый с проблемой, иначе первый не подключенный и не пропущенный) и несет единственную синюю кнопку; остальные строки
 * компактные, действие у них ссылкой, вторичное («Пропустить», «Отключить») в меню «⋯». Любую строку можно открыть напрямую,
 * сервис можно пропустить и вернуться позже. Кнопка раскрытого шага ведет в помощник по шагам (guided=1), который продолжает со следующего.
 * Состояние каждой строки берется из ответов сервера; пометка «пропущено» только выбор клиента в этом браузере.
 */
export function Connections() {
  const api = useApi();
  const me = useMe();
  const { hash } = useLocation();
  const { refresh, refreshQuiet } = useSession();
  const skipped = useSkipped(me.client.id);
  const kind = publishKind(me.site?.engine, me.site?.blog_place, me.site?.repo_kept);
  const wordpress = useLoadable(() => api.getWordPressAccess(), Boolean(me.site) && kind === "wordpress");
  const repo = useLoadable(() => api.getRepoAccess(), Boolean(me.site) && kind === "repo");
  const blog = useLoadable(() => api.getBlog(), Boolean(me.site) && kind === "blog");
  // Подтверждение относится к номеру или сайту Вебмастера и к адресу сайта, которые были на экране: их сменили в другом окне, и вопрос закрывается.
  const [asked, setAsked] = useState<{ id: ServiceId; what: string } | null>(null);
  const picked = (id: ServiceId) => JSON.stringify([me.site?.url ?? null, (id === "metrika" ? me.site?.metrika_counter_id : id === "webmaster" ? me.site?.webmaster_host_id : null) ?? null]);
  const confirming = asked && asked.what === picked(asked.id) ? asked.id : null;
  const setConfirming = (id: ServiceId | null) => setAsked(id && { id, what: picked(id) });
  useEffect(() => {
    if (asked && confirming === null) setAsked(null);
  }, [asked, confirming]);
  const [setup, setSetup] = useState<Loadable<SiteSetup | null>>({ status: "loading" }); // читает карточка «Настройка сайта» ниже
  const [googleSite, setGoogleSite] = useState<GoogleSiteAdd | null>(null); // читает карточка «Сайт в Google» ниже
  const [busy, setBusy] = useState<ServiceId | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [focusReq, setFocusReq] = useState<FocusReq | null>(null);

  // После действия нажатая кнопка исчезает или меняется: фокус ставим на парную кнопку или на заголовок строки (WCAG 2.4.3).
  useLayoutEffect(() => {
    if (!focusReq) return;
    const root = document.querySelector<HTMLElement>(`[data-service="${focusReq.id}"]`);
    const el = root?.querySelector<HTMLElement>(`[data-act="${focusReq.act}"]`) ?? root?.querySelector<HTMLElement>("[data-heading]");
    el?.focus();
    setFocusReq(null);
  }, [focusReq]);

  const views = serviceViews(me, skipped, {
    wordpress: me.site && kind === "wordpress" ? wordpress : undefined,
    repo: me.site && kind === "repo" ? repo : undefined,
    blog: me.site && kind === "blog" ? blog : undefined,
    setup: setupMatters(me) ? setup : undefined,
    googleSite,
  });

  const ya = yandex(me);
  const staff = isStaff(me);
  const [tg, setTg] = useState<ChannelState>(CHANNEL_LOADING);
  const [vk, setVk] = useState<ChannelState>(CHANNEL_LOADING);
  const [threads, setThreads] = useState<ChannelState>({ ...CHANNEL_LOADING, hidden: true }); // открыт не всем: строка появится, когда ответит сервер
  const [dzen, setDzen] = useState<ChannelState>(CHANNEL_LOADING);
  const [group, setGroup] = useState<ChannelState>(CHANNEL_LOADING);
  // Ссылку создали или отозвали, настройку запустили: дело на сейчас могло смениться.
  const [asks, setAsks] = useState(0);
  useEffect(() => {
    const again = () => setAsks((n) => n + 1);
    const off = [onSetupChanged("invite", again), onSetupChanged("setup", again)];
    return () => off.forEach((f) => f());
  }, []);
  const next = useNextStep(me, [String(asks), tg.status === "loading" ? null : tg.status, vk.status === "loading" ? null : vk.status, setup.status !== "ready" ? null
    : JSON.stringify(setup.data && [setup.data.status, setup.data.held, setup.data.needs.map((n) => [n.code, n.reason])])]);
  // Порядок выбираем один раз при открытии: клиент подтвердит доступ, и карточка со ссылкой не уедет из-под рук.
  const [accessFirst] = useState(() => staff && isOwner(me) && Boolean(me.site) && ya?.status !== "connected");
  // Дело делают в карточке этого экрана (ссылка клиенту, «Настройка сайта»): она и стоит первой. Место выбираем один раз по той же причине.
  const doneIn = next.status !== "ready" ? null : LINK_STEPS.includes(next.code) ? "access" : next.code === "site_setup" ? "setup" : null;
  // Ссылка уже отправлена или доступ уже дан: просьба отправить ее неверна, чего ждем, говорит карточка (замечание 29)
  const askLink = accessFirst && (next.status === "off" || (next.status === "ready" && ["ask_access", "ask_access_again"].includes(next.code)));
  const [lead, setLead] = useState<"access" | "setup" | "none" | null>(accessFirst ? "access" : null);
  useEffect(() => {
    if (next.status === "ready") setLead((x) => x ?? doneIn ?? "none");
  }, [next.status, doneIn]);
  const yaStatus = CONNECTION_STATUS[ya?.status ?? "not_connected"];
  // После согласия Яндекса возвращаемся сюда же, а не на «Обзор» (Issue #695).
  const yaConnect = () => void beginConnect(api, CONNECTIONS_PATH).catch((e) => setError(errorText(e)));
  const yaInfo = yandexRow(me, views);
  const yaRow: RowModel = yaInfo.skippedWithServices
    ? { id: "yandex", title: "Доступ к Яндексу", about: YANDEX_ABOUT, state: "skipped", note: yaInfo.note, badge: STATE_LABEL.skipped }
    : { id: "yandex", title: "Доступ к Яндексу", about: YANDEX_ABOUT, state: yaInfo.state, note: yaInfo.note, badge: yaStatus };
  const rows: RowModel[] = views.map((v) => ({ id: v.id, title: v.title, about: v.about, state: v.state, note: v.note, badge: badgeOf(v), v }));
  rows.splice(1, 0, yaRow); // порядок шагов: сайт, доступ к Яндексу, Метрика, Вебмастер, ...

  const isBad = (r: RowModel) => r.state === "action_required" || r.state === "error";
  let cur = rows.findIndex(isBad);
  if (cur < 0) cur = rows.findIndex((r) => r.state !== "connected" && r.state !== "configured" && r.state !== "skipped" && r.state !== "no_data" && r.state !== "loading" && !r.v?.lead?.self);
  // Главная кнопка «Подключить Яндекс» подключила бы сотруднику его собственный аккаунт: сначала ссылка клиенту, строка остается со ссылкой.
  if ((accessFirst && rows[cur]?.id === "yandex") || next.status !== "off") cur = -1; // дело на сейчас сотруднику говорит верх экрана, вторая синяя кнопка не нужна
  // Сводка из той же функции, что у «Обзора» (Issue #568): одни числа на обоих экранах.
  const title = connectionsSummary(me, views).title;

  function mark(v: ServiceView, on: boolean) {
    if (!setSkipped(me.client.id, v.id, on)) toast("Браузер не дал запомнить пометку: после закрытия страницы она пропадет");
    else toast(on ? `Пропущено: ${v.title}. Вернуться можно в любой момент` : `Возвращено в список: ${v.title}`);
    setFocusReq({ id: v.id, act: "more" });
  }

  async function disconnect(id: "metrika" | "webmaster") {
    if (!me.site) return;
    setBusy(id);
    setError(null);
    try {
      await api.saveSite({
        url: me.site.url,
        engine: me.site.engine,
        metrika_counter_id: id === "metrika" ? null : me.site.metrika_counter_id,
        ...(id === "webmaster" ? { webmaster_host_id: null, expected: expectedSite(me.site) } : { expected: expectedButHost(me.site) }),
      });
      setSkipped(me.client.id, id, false); // клиент отключил сам: устаревшая пометка «пропущено» не нужна
      await refresh();
      setConfirming(null);
      toast(id === "metrika" ? "Счетчик отключен" : "Сайт Вебмастера отключен");
      setFocusReq({ id, act: "heading" });
    } catch (e) {
      setError(errorText(e));
      if (isSiteChanged(e)) void refreshQuiet().catch(() => undefined);
    } finally {
      setBusy(null);
    }
  }

  // Ссылку клиенту отправляет сотрудник. Владелец-клиент видит карточку, когда она ему нужна: ссылка еще действует (решает сама карточка),
  // доступ по ней уже выдан или он пришел за ней сам (плашка, «Отправить ссылку владельцу»).
  const invited = Boolean(ya?.delegated || google(me)?.delegated) || hash === "#access-invite";
  const access = <AccessInvite key="access" onlyActive={!isTeam(me) && !invited} main={next.status === "ready" && next.mine && doneIn === "access" && lead === "access"} />;
  const days = isTeam(me) && me.site && <ConnectionDays key="days" folded={staff} />;
  // ключ: при смене проекта код и найденный канал сбрасываются
  const telegramKey = `${me.client.id}:${me.membership_role}:${Boolean(me.support)}`;
  const vkKey = `vk:${telegramKey}`;
  const reportKey = `report:${telegramKey}:${me.site?.url ?? ""}`;
  const channelRows = (
    <>
      <ChannelRow id="telegram" title="Telegram-канал" state={tg} unfold={!staff}>
        <TelegramAccess key={telegramKey} onState={setTg} />
      </ChannelRow>
      {reportGroupShown(me) && (
        <ChannelRow id="report-group" title="Группа Telegram для отчета" note={staff ? "Отчеты клиенту за неделю и месяц, по желанию" : "Отчеты за неделю и месяц, по желанию"} state={group} unfold={!staff}>
          <ReportGroup key={reportKey} onState={setGroup} />
        </ChannelRow>
      )}
      <ChannelRow id="vk" title="Сообщество ВКонтакте" state={vk} unfold={!staff}>
        <VkAccess key={vkKey} onState={setVk} />
      </ChannelRow>
      <ChannelRow id="threads" title="Профиль Threads" state={threads} unfold={!staff}>
        <ThreadsAccess key={`threads:${telegramKey}`} onState={setThreads} />
      </ChannelRow>
      <ChannelRow id="dzen" title="Дзен" note="Статьи с сайта или посты из Telegram, по желанию" state={{ ...dzen, muted: dzen.status === "active" && !dzen.feed && Boolean(tg.muted) }} unfold={!staff}>
        <DzenAccess key={`dzen:${telegramKey}`} channel={tg.status === "loading" ? null : `${tg.status}:${tg.name ?? ""}`} onState={setDzen} />
      </ChannelRow>
    </>
  );
  const channels = [
    // клиенту отдельным блоком: в счет «Подключено N из M» каналы не входят
    !staff && (
      <section key="social" className="card stack" aria-labelledby="c-social">
        <div className="cx-sum">
          <h2 id="c-social">Анонсы и отчет</h2>
        </div>
        <ul className="list cx-list">{channelRows}</ul>
      </section>
    ),
  ];
  const list = (
    <section key="list" className="card stack" aria-labelledby="c-summary">
      <div className="cx-sum">
        <h2 id="c-summary">{staff ? "Что подключено" : title}</h2>
        {!staff && (
          <div className="progress" aria-hidden="true">
            {rows.map((r, i) => (
              <span key={r.id} className={r.state === "connected" || r.state === "configured" ? "ok" : r.state === "error" ? "crit" : isBad(r) ? "warn" : i === cur ? "on" : ""} />
            ))}
          </div>
        )}
      </div>
      <ol className="list cx-list">
        {rows.map((r, i) => (
          <ServiceRow
            key={r.id}
            row={r}
            index={i}
            open={i === cur}
            needsHint={r.id === "yandex" && needsYandexHint(me)}
            byLink={r.id === "yandex" && Boolean(ya?.delegated)}
            reconnect={Boolean(ya && ya.status !== "not_connected")}
            confirming={r.v ? confirming === r.v.id : false}
            busy={r.v ? busy === r.v.id : false}
            onRetry={r.id === "access" && kind === "repo" && repo.status === "failed" ? repo.retry : r.id === "access" && wordpress.status === "failed" ? wordpress.retry : r.id === "blog" && blog.status === "failed" ? blog.retry : undefined}
            onYandex={yaConnect}
            onSiteSaved={() => setFocusReq({ id: "site", act: "heading" })}
            onSkip={(on) => r.v && mark(r.v, on)}
            onAskDisconnect={() => {
              if (!r.v) return;
              setConfirming(r.v.id);
              setFocusReq({ id: r.v.id, act: "confirm" });
            }}
            onCancel={() => {
              if (!r.v) return;
              setConfirming(null);
              setFocusReq({ id: r.v.id, act: "more" });
            }}
            onDisconnect={() => r.v && void disconnect(r.v.id as "metrika" | "webmaster")}
          />
        ))}
        {staff && channelRows}
      </ol>
    </section>
  );
  const other = !isTeam(me) && !invited && isOwner(me) && me.site && (ya?.status !== "connected" || (googleVisible(me) && google(me)?.status !== "connected")) && (
    <p key="other" className="small muted">
      Яндекс или Google на аккаунте другого человека? <Link to={ACCESS_INVITE_PATH}>Отправить ссылку владельцу</Link>
    </p>
  );
  // Синяя кнопка одна: в карточке настройки, только когда дело в ней и она стоит первой. Иначе главная кнопка у плашки или у ссылки клиенту.
  const setupCards = [<SiteSetupCard key="setup" onState={setSetup} quiet={next.status === "ready" && !(doneIn === "setup" && lead === "setup")} />, <GoogleSiteCard key="google-site" onState={setGoogleSite} quiet={next.status === "ready"} />];
  const now = next.status === "ready" && (doneIn === null || doneIn !== lead || (doneIn === "setup" && setup.status === "failed")) && <NowStep key="now" next={next} />;
  // Сотруднику сверху одно дело, ниже один список площадок, ниже ссылка клиенту (№1206, замечание 24). «Данные по дням» нужны редко: строкой внизу (Issue #1316).
  const order = !staff ? [list, other, setupCards, access, days, ...channels]
    : lead === "access" ? [now, access, list, setupCards, ...channels, days]
    : lead === "setup" ? [now, setupCards, list, access, ...channels, days] : [now, list, setupCards, access, ...channels, days];

  return (
    <>
      <PageHead title="Подключения" sub={staff && askLink ? "Отправьте клиенту одну ссылку. Когда он подтвердит доступ, ниже появятся данные его сайта. Пароли не нужны." : staff ? undefined : "Основные пароли мы не просим. Данные аналитики читаем, отправляем в Вебмастер карту сайта и просим Яндекс зайти на новые и исправленные страницы. Создать счетчик или подтвердить сайт можем лишь после вашего разрешения."} />
      {error && <Banner kind="crit">{error}</Banner>}
      <div className="cx-wrap">{order}</div>
    </>
  );
}

const CHANNEL_LOADING: ChannelState = { status: "loading", hidden: false, name: null };
/** Дело делают в карточке «Запросить доступы у клиента» (коды sites_overview.py). */
const LINK_STEPS = ["ask_access", "ask_access_again", "wait_access"];
const CHANNEL_BADGE: Record<ChannelState["status"], { label: string; tone?: Tone; state: ConnState }> = {
  loading: { label: "Загружаем", state: "loading" },
  failed: { label: "Нет данных", state: "no_data" },
  none: { label: "Не подключено", state: "not_connected" },
  active: { label: "Подключено", tone: "ok", state: "connected" },
  needs_action: { label: "Нужно действие", tone: "warn", state: "action_required" },
};
/** Группа подключена, но оба отчета выключены: то же слово, что внутри карточки. */
const GROUP_OFF: (typeof CHANNEL_BADGE)["none"] = { label: "Отчеты выключены", state: "not_connected" };
const CHANNEL_MUTED: (typeof CHANNEL_BADGE)["active"] = { label: "На паузе", tone: "warn", state: "action_required" };

/** Перенос в Дзен идет без нас, поэтому «Подключено» здесь не говорим. */
const DZEN_NAMED: (typeof CHANNEL_BADGE)["active"] = { label: "Адрес указан", state: "connected" };
const DZEN_FEED: (typeof CHANNEL_BADGE)["active"] = { label: "Статьи лентой", state: "connected" };

/** Канал для анонсов строкой того же списка: карточка раскрывается здесь же и по ссылке `/connect#telegram`. Свернутая остается на странице и знает состояние.
 * Клиенту строка с вопросом или причиной сбоя (alert) открывается сама. */
function ChannelRow({ id, title, note = "Анонсы статей, по желанию", state, unfold, children }: { id: "telegram" | "vk" | "threads" | "dzen" | "report-group"; title: string; note?: string; state: ChannelState; unfold: boolean; children: React.ReactNode }) {
  const { hash, key } = useLocation();
  const [open, setOpen] = useState(hash === `#${id}`);
  useEffect(() => {
    if (hash === `#${id}`) setOpen(true);
  }, [hash, key, id]);
  const alert = unfold && Boolean(state.alert);
  useEffect(() => {
    if (alert) setOpen(true);
  }, [alert]);
  const off = id === "report-group" && state.status === "none" && state.name !== null;
  const badge = state.asks ? CHANNEL_BADGE.needs_action : state.muted ? CHANNEL_MUTED : id === "dzen" && state.status === "active" ? (state.feed ? DZEN_FEED : DZEN_NAMED) : off ? GROUP_OFF : CHANNEL_BADGE[state.status];
  const warn = badge.tone === "warn";
  return (
    <li className={`cx-row${open ? " is-open" : ""}`} data-service={id} data-state={badge.state} hidden={state.hidden}>
      <span className={`cx-ico${warn ? " warn" : state.status === "active" ? " ok" : ""}`} aria-hidden="true">
        {warn ? BANG : state.status === "active" ? CHECK : null}
      </span>
      <h3 className="cx-name">{title}</h3>
      <p className="cx-note">{state.asks ? state.asks : state.name && state.url ? <a href={state.url} target="_blank" rel="noopener noreferrer">{state.name}</a> : state.name ?? note}</p>
      {state.pause && !state.asks
        ? <button className="cx-switch" role="switch" aria-checked={!state.muted} aria-label={`${title}: анонсы`} aria-disabled={state.pause.busy} onClick={() => state.pause?.set(Boolean(state.muted))}>
          {state.muted ? "На паузе" : "Включено"}
        </button>
        : <span className={`badge ${badge.tone ?? ""} st-${badge.state}`}>{badge.label}</span>}
      <span className="cx-act">
        <button className="cx-link" aria-expanded={open} aria-controls={`b-${id}`} aria-label={`${title}: ${open ? "свернуть" : "открыть"}`} onClick={() => setOpen((x) => !x)}>
          {open ? "Свернуть" : state.status === "none" && !state.asks && !off ? "Подключить" : "Открыть"}
        </button>
      </span>
      <div className="cx-body cx-channel" id={`b-${id}`} hidden={!open}>
        {children}
      </div>
    </li>
  );
}

/** Куда ведет синяя кнопка раскрытого шага: помощник продолжит со следующего шага. Блог открывается на шаге «Доступ» (access). */
function guidedTarget(id: ServiceId): string {
  return `${TARGET[id].split("?")[0]}?step=${id === "blog" ? "access" : id}&guided=1`;
}

function ServiceRow({
  row,
  index,
  open,
  needsHint,
  byLink,
  reconnect,
  confirming,
  busy,
  onRetry,
  onYandex,
  onSiteSaved,
  onSkip,
  onAskDisconnect,
  onCancel,
  onDisconnect,
}: {
  row: RowModel;
  index: number;
  open: boolean;
  needsHint: boolean;
  /** Доступ давал клиент по ссылке: заново его дает тоже он. */
  byLink: boolean;
  reconnect: boolean;
  confirming: boolean;
  busy: boolean;
  onRetry?: () => void;
  onYandex: () => void;
  onSiteSaved: () => void;
  onSkip: (on: boolean) => void;
  onAskDisconnect: () => void;
  onCancel: () => void;
  onDisconnect: () => void;
}) {
  const { v, state } = row;
  const isSkipped = state === "skipped";
  const canSkip = Boolean(v?.skippable) && !isSkipped && (state === "not_connected" || state === "in_progress" || state === "no_data");
  // «Отключить» только у подключенного: при «нужно действие» главное дело это исправить подключение.
  const canDisconnect = Boolean(v?.canDisconnect) && state === "connected";
  // Пока открыто подтверждение отключения, пунктов меню нет, значит нет и кнопки «⋯».
  const hasMenu = canSkip || isSkipped || (canDisconnect && !confirming);
  const heading = `c-${row.id}`;
  const popId = useId();
  const [menu, setMenu] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);

  // Меню «⋯»: Escape и клик снаружи закрывают, Escape возвращает фокус на кнопку; стрелки ходят по пунктам.
  useEffect(() => {
    if (!menu) return;
    pop.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const onDown = (e: MouseEvent) => {
      if (!pop.current?.contains(e.target as Node) && !btn.current?.contains(e.target as Node)) setMenu(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMenu(false);
        btn.current?.focus();
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End") {
        const items = [...(pop.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
        if (items.length === 0) return;
        e.preventDefault();
        const at = items.indexOf(document.activeElement as HTMLElement);
        const to = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 : (at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items[to].focus();
      } else if (e.key === "Tab") {
        // Фокус сначала на «⋯», тогда Tab уходит к следующему элементу после него, а не назад в строку.
        setMenu(false);
        btn.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menu]);
  const pick = (fn: () => void) => () => {
    setMenu(false);
    fn();
  };

  // Частично подключенное (у Google: выбранное не работает; невыбранный GA4 не в счет, решение 802) без зеленой галочки: она значила бы «все готово».
  const icon =
    state === "connected" && !v?.partial ? (
      <span className="cx-ico ok" aria-hidden="true">
        {CHECK}
      </span>
    ) : state === "configured" ? (
      <span className="cx-ico" aria-hidden="true">
        {CHECK}
      </span>
    ) : state === "action_required" ? (
      <span className="cx-ico warn" aria-hidden="true">
        {BANG}
      </span>
    ) : state === "error" ? (
      <span className="cx-ico crit" aria-hidden="true">
        {BANG}
      </span>
    ) : (
      <span className={`cx-ico${open ? " cur" : ""}`} aria-hidden="true">
        {index + 1}
      </span>
    );

  let action: React.ReactNode = null;
  if (!open) {
    if (row.id === "yandex") {
      if (state !== "connected" && byLink)
        action = (
          <Link className="cx-link" to={ACCESS_INVITE_PATH}>
            Запросить доступ
          </Link>
        );
      else if (state !== "connected")
        action = (
          <button className="cx-link" onClick={onYandex}>
            {reconnect ? "Подключить заново" : "Подключить"}
          </button>
        );
    } else if (v) {
      action = (
        <Link className="cx-link" to={v.lead?.to ?? TARGET[v.id]}>
          {primaryLabel(v)}
        </Link>
      );
    }
  }

  let body: React.ReactNode = null;
  if (open && row.id === "yandex") {
    body = (
      <>
        {needsHint && <p className="small muted">{EMAIL_USER_YANDEX_HINT}</p>}
        <div className="row">
          {byLink ? (
            <Link className="btn primary" to={ACCESS_INVITE_PATH}>
              Запросить доступ
            </Link>
          ) : (
            <button className="btn primary" onClick={onYandex}>
              {reconnect ? "Подключить заново" : "Подключить Яндекс"}
            </button>
          )}
        </div>
      </>
    );
  } else if (open && v) {
    body =
      v.id === "site" && state === "not_connected" ? (
        <QuickSite hint={false} onSaved={onSiteSaved} />
      ) : (
        <div className="row">
          <Link className="btn primary" to={v.lead?.to ?? guidedTarget(v.id)}>
            {primaryLabel(v)}
          </Link>
          {canSkip && (
            <button className="btn ghost" onClick={() => onSkip(true)}>
              Пропустить
            </button>
          )}
        </div>
      );
  }

  return (
    <li className={`cx-row${open ? " is-open" : ""}${v?.partial && state === "connected" ? " cx-partial" : v?.longNote && (state === "connected" || (v.lead && !open)) ? " cx-long" : ""}`} data-service={row.id} data-state={state}>
      {icon}
      <h3 className="cx-name" id={heading} data-heading tabIndex={-1}>
        {row.title}
      </h3>
      {!open && row.note && (
        <p className={`cx-note${v?.partial || v?.longNote ? " wrap" : ""}`} title={row.note}>
          {row.note}
        </p>
      )}
      <span className={`badge ${row.badge.tone ?? ""} st-${state === "connected" && v?.partial ? "partial" : state === "connected" && v?.badge ? "own" : state}`}>{row.badge.label}</span>
      <span className="cx-act">
        {action}
        {onRetry && (
          <button className="cx-link cx-retry" onClick={onRetry}>
            Повторить
          </button>
        )}
        {hasMenu && (
          <span className="cx-menu">
            <button ref={btn} className="btn ghost cx-more" data-act="more" aria-label={`Еще: ${row.title}`} aria-haspopup="menu" aria-expanded={menu} aria-controls={menu ? popId : undefined} onClick={() => setMenu((x) => !x)}>
              {DOTS}
            </button>
            {menu && (
              <div className="pop cx-pop" id={popId} role="menu" aria-label={`Действия: ${row.title}`} ref={pop}>
                {canSkip && (
                  <button className="it" role="menuitem" onClick={pick(() => onSkip(true))}>
                    Пропустить
                  </button>
                )}
                {isSkipped && (
                  <button className="it" role="menuitem" onClick={pick(() => onSkip(false))}>
                    Не пропускать
                  </button>
                )}
                {canDisconnect && (
                  <button className="it" role="menuitem" onClick={pick(onAskDisconnect)}>
                    Отключить
                  </button>
                )}
              </div>
            )}
          </span>
        )}
      </span>
      {open && (
        <div className="cx-body">
          <p className="now">{row.note}</p>
          <p className="about">{row.about}</p>
          {body}
        </div>
      )}
      {row.id === "google" && <GoogleAiNote />}
      {confirming && v && (
        <div className="cx-body stack" role="group" aria-label={`Отключить: ${v.title}`}>
          <p className="small">
            {v.id === "metrika" ? "Мы перестанем читать выбранный счетчик." : "Мы перестанем читать выбранный сайт в Вебмастере."} Доступ к Яндексу остается, его можно отозвать в «Настройках».
          </p>
          <div className="row">
            <button className="btn primary" data-act="confirm" disabled={busy} onClick={onDisconnect}>
              {busy ? "Отключаем…" : "Да, отключить"}
            </button>
            <button className="btn ghost" disabled={busy} onClick={onCancel}>
              Отмена
            </button>
          </div>
        </div>
      )}
    </li>
  );
}
