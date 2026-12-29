import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useApi } from "../api/context";
import { activeProject } from "../api/project";
import { ApiRequestError } from "../api/types";
import type { AccessLink, AccessLinkReason, AccessLinkStatus, Me } from "../api/types";
import { useMe, useSession } from "../auth/session";
import { errorText } from "../errors";
import { githubNext, githubText } from "../accessGithub";
import { hasSection, isOwner } from "../roles";
import { decodeHost } from "../domain";
import { qrMatrix, qrPath } from "../qr/matrix";
import type { Engine, SiteSetup, SiteSetupChannel } from "../api/types";
import { connectGuideUrl, engineChannel, siteKindText } from "../connectGuide";
import { blogLag, common, connectionMark, onSetupChanged, setupChanged } from "../siteSetup";
import { firstProbe } from "../loadProbe";
import { Consent } from "./SiteSetupCard";
import { TELEGRAM_CHANGED } from "../tgChannel";
import { useHashAnchor } from "../ui/useHashAnchor";

const LABEL: Record<AccessLinkStatus, string> = {
  pending: "ждем клиента",
  waiting: "клиент открыл страницу входа",
  connected: "подключено",
  skipped: "клиент пропустил",
  failed: "не подключилось",
  missing: "не подключено",
  lost: "доступ перестал работать, отправьте новую ссылку",
};

const TELEGRAM: Record<NonNullable<AccessLink["telegram"]>, string> = {
  pending: "ждем клиента",
  waiting: "ждем код в канале или подтверждение",
  connected: "подключен",
  missing: "не подключен",
  lost: "доступ к каналу потерян, причина в строке «Telegram-канал»",
};

const SOCIAL = { tg: "Telegram", vk: "ВКонтакте", dzen: "Дзен" } as const;

/** Что клиент ответил про соцсети и что из этого сделал. Ответа еще нет: говорим только о подключенном. */
function socialRows({ social, active }: AccessLink): string[] {
  if (!social) return [];
  const chosen = social.chosen, wait = active ? "ждем клиента" : "не подключено";
  return [
    chosen === null ? (active ? "Соцсети: клиент еще не ответил, какие у него есть" : null)
      : chosen.length ? `Соцсети клиента: ${chosen.map((c) => SOCIAL[c]).join(", ")}` : "Соцсети: клиент ответил, что их нет",
    social.vk === "connected" ? `Сообщество ВКонтакте: подключено${social.vk_group ? `, «${social.vk_group}». Проверьте, что это сообщество клиента` : ""}`
      : social.vk === "lost" ? "Сообщество ВКонтакте: ключ перестал действовать, причина в строке «Сообщество ВКонтакте»"
        : chosen?.includes("vk") ? `Сообщество ВКонтакте: ${wait}` : null,
    social.dzen ? `Дзен: адрес указан, ${social.dzen.replace("https://", "")}` : chosen?.includes("dzen") ? `Дзен: ${active ? "ждем адрес канала" : "адрес не указан"}` : null,
  ].filter((row): row is string => row !== null);
}

const WORDPRESS: Record<NonNullable<AccessLink["wordpress"]>, string> = {
  pending: "ждем клиента",
  connected: "доступ для статей есть",
  missing: "доступа нет",
  lost: "сайт перестал принимать доступ, отправьте новую ссылку",
};

const BLOG: Record<NonNullable<AccessLink["blog"]>["status"], string> = {
  offer: "",
  pending: "ждем, когда клиент добавит запись домена. Она на странице по ссылке",
  fix: "домен подтвержден, но блог не откроется, пока клиент не исправит запись домена",
  wait: "запись домена проверяем сами",
  done: "домен подключен, статьи будут выходить там",
};

function blogText(status: NonNullable<AccessLink["blog"]>["status"], active: boolean): string {
  const text = BLOG[status] ?? "нет данных";
  if (status !== "fix") return text;
  return `${text}. ${active ? "Что исправить, написано на странице по ссылке" : "Создайте новую ссылку: на ее странице написано, что исправить"}`;
}

function wordpressText(data: AccessLink): string {
  // ссылка действует: новая оборвала бы остальные незаконченные шаги
  if (data.wordpress === "lost" && data.active) return "сайт перестал принимать доступ. Попросите клиента открыть ту же ссылку и нажать «Подключить сайт повторно»";
  return (data.wordpress && WORDPRESS[data.wordpress]) || "нет данных";
}

const REASON: Record<AccessLinkReason, string> = {
  denied: "клиент не подтвердил доступ",
  scopes: "клиент снял часть отметок доступа",
  other_account: "сервис уже подключен. Чтобы сменить аккаунт, сначала отключите сервис в «Настройках»",
  unavailable: "сервис не ответил, клиенту нужно попробовать еще раз",
  too_many: "в аккаунте клиента очень много сайтов, этот среди них не нашелся. Попросите войти в аккаунт, где он есть",
  saved: "сайт был подключен через другой аккаунт, а у этого прав на сайт не видно. Попросите клиента войти в прежний аккаунт",
  expired: "клиент начал вход и не закончил. Попросите открыть ту же ссылку и войти еще раз",
  disconnected: "сервис отключен в кабинете, по прежней ссылке он не вернется. Если он нужен, отправьте новую",
  unproven: "прав на этот сайт у аккаунта не видно. Прежде чем добавлять сайт в Вебмастер, убедитесь, что это аккаунт клиента",
};

const CONFIRM = {
  revoke: "Отозвать ссылку? Она перестанет открываться, уже подключенное останется.",
  reissue: "Создать новую ссылку? Прежняя сразу перестанет действовать.",
  forget: "Начать с нового аккаунта? Снимем прежний счетчик Метрики и сайт Вебмастера, сотрем прежний доступ и создадим новую ссылку. Сотрутся выбранные цели заявок, поисковые запросы Вебмастера и недели чтения статей, итоговые числа останутся. Код на сайте не меняем.",
};

/** Google подключен, но часть прав клиент не отметил: какого не хватает и кто делает следующий шаг. */
function gapText(data: AccessLink, gap: ("gsc" | "ga4")[]): string {
  const names = gap.map((x) => (x === "gsc" ? "Search Console" : "GA4")).join(" и ");
  const reason = data.reasons?.google;
  const last = reason === "other_account" ? ". Клиент вошел в другой аккаунт, прежний доступ остался"
    : reason === "unproven" ? ". Прав на этот сайт у аккаунта не видно, проверьте, что числа относятся к сайту клиента" : "";
  const next = data.google_gap_skipped ? "Клиент это право пропустил" + (gap.includes("gsc") ? ", без него не видно запросов из Google" : ", для работы оно не обязательно")
    : data.active ? "Клиент может добавить его по той же ссылке" : "Чтобы добавить его, отправьте клиенту новую ссылку";
  return `подключено не полностью, нет доступа к ${names}${last}. ${next}`;
}

const SAME_ACCOUNT = "тому же аккаунту Google: входить заново не нужно";
const GSC_NOTE = {
  none: `Google подключен, но сайт в Search Console не выбран. Если на шаге Google его нет или есть только раздел, попросите владельца открыть доступ ко всему сайту ${SAME_ACCOUNT}.`,
  part: `В Search Console выбран только раздел сайта: числа будут по нему, а не по всему сайту. Попросите владельца открыть доступ ко всему сайту ${SAME_ACCOUNT}.`,
  other: "В Search Console выбран ресурс другого адреса: чисел этого сайта он не покажет. Выберите другой.",
};
/** Что в подключенном Google осталось без выбора или выбрано не то: шаг сотрудника. */
export function googleNotes(data: AccessLink): string[] {
  const { gsc = null, ga4 = [] } = data.google_notes ?? {};
  const codes = ga4.length > 1 ? `работают коды GA4 ${ga4.join(", ")}, а их ресурс` : `работает код GA4 ${ga4[0]}, а его ресурс`;
  return [
    ...(gsc ? [GSC_NOTE[gsc]] : []),
    ...(ga4.length ? [`При последней проверке на сайте ${codes} не выбран. Если на шаге Google его нет, попросите владельца открыть доступ к нему ${SAME_ACCOUNT}. Ресурс, общий с другим сайтом, по ссылке клиента не показываем. Остальное работает.`] : []),
  ];
}

/** Строка состояния сервиса: причина отказа, если сервер ее назвал. */
export function stateText(data: AccessLink, service: "yandex" | "google"): string {
  const reason = data.reasons?.[service];
  const label = LABEL[data[service]] ?? "нет данных";
  if (reason === "expired" || reason === "disconnected") return REASON[reason];
  // права пропали, а ссылка действует: клиент вернет доступ по ней же
  if (data[service] === "lost" && data.active) return "доступ перестал работать. Попросите клиента войти еще раз по той же ссылке или отправьте новую";
  if (service === "google" && data.google === "connected" && data.google_gap?.length) return gapText(data, data.google_gap);
  if (service === "google" && reason === "saved") return `${label}: ${REASON.saved}. Если его больше нет, отключите Google в «Настройках» и отправьте новую ссылку`;
  if (service === "google" && reason === "unproven") return `${label}: прав на этот сайт у аккаунта не видно. Проверьте, что числа относятся к сайту клиента`;
  if (reason && REASON[reason]) return `${label}: ${REASON[reason]}`;
  return data[service] === "missing" && data.active ? `${label}: в аккаунте клиента этого сайта нет` : label;
}

/** Почему прежняя ссылка больше не действует. Подключенное по ней работает, остального от клиента уже никто не ждет. */
export function endedText(data: AccessLink): string | null {
  if (data.active || !data.ended) return null;
  return `${data.ended === "revoked" ? "Ссылка отозвана" : "Срок ссылки истек"}, клиент по ней ничего подключить не может. Чего не хватает, запросите новой ссылкой.`;
}

/** Подключение Google на сервере выключено: клиент его не увидит, ждать от него нечего. Работающий доступ показываем. */
const noGoogle = (data: AccessLink) => data.google_available === false && data.google !== "connected";

/** Та же ли ссылка действует. Во время выката один из двух ответов бывает без номера: тогда сверяем срок. */
function sameLink(a: AccessLink, b: AccessLink): boolean {
  if (!a.active || !b.active) return a.active === b.active;
  return a.id && b.id ? a.id === b.id : a.expires_at === b.expires_at;
}

export function siteDomain(url: string | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return ["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password
      ? parsed.hostname.toLowerCase() : null;
  } catch {
    return null;
  }
}

/**
 * Кто пишет клиенту (отчет TERO: без отправителя письмо похоже на мошенническое). Имя из Яндекса; логин и начало почты
 * вместо имени не подходят, тогда называем команду. Не сотрудник отправляет ссылку от себя, а не от Echo AI.
 */
export function senderLine(me: Pick<Me, "user" | "platform_role">): string {
  const { display_name, yandex_login, email } = me.user;
  const name = display_name?.trim();
  // Яндекс без имени отдает логин, а совсем пустое имя сервер заменяет словом «Клиент»
  const plain = (s?: string | null) => s?.trim().toLowerCase().replace(/[._]/g, "-");
  const real = name && !name.includes("@") && ![yandex_login, email?.split("@")[0], "Клиент"].some((x) => plain(x) === plain(name)) ? name : null;
  if (me.platform_role === "client") return real ? `Это ${real}. Сайтом займется сервис Echo AI.` : "Пишу по поводу сервиса Echo AI, который займется сайтом.";
  return real ? `Это ${real} из Echo AI.` : "Пишет команда Echo AI.";
}

export function invitationMessage(sender: string, domain: string, url: string, guide: string): string {
  return `Здравствуйте! ${sender} Чтобы мы начали работу с сайтом ${decodeHost(domain)}, откройте ссылку и пройдите короткие шаги. Чего у вас нет, пропустите. Регистрация в Echo AI не нужна, пароли мы не просим.\n\nСсылка для подключения, действует 7 дней:\n${url}\n\nИнструкция с картинками:\n${guide}`;
}

function safeInviteUrl(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    return url.href;
  } catch {
    return null;
  }
}

function InviteQr({ url }: { url: string }) {
  let matrix: boolean[][];
  try {
    matrix = qrMatrix(url);
  } catch {
    return <p role="alert">Не удалось построить QR-код. Используйте ссылку.</p>;
  }
  const size = matrix.length + 8;
  return <svg role="img" aria-label="QR-код приглашения" viewBox={`0 0 ${size} ${size}`} width="240" height="240" style={{ maxWidth: "100%", height: "auto" }} shapeRendering="crispEdges">
    <rect width={size} height={size} fill="white" />
    <path d={qrPath(matrix)} fill="black" />
  </svg>;
}

// Буфер обмена один на все сайты: копия, начатая раньше, может записаться после более новой и заменить ее (№1206)
let copiesStarted = 0;
let lastCopied = { n: 0, text: "" };
const COPY_OVERWRITTEN = "echo-copy-overwritten";

/** main: это главное дело экрана, кнопка выдачи синяя. onlyActive: клиенту карточка нужна, пока ссылка действует; показанная раз остается, чтобы итог отзыва было видно. */
export default function AccessInvite({ onlyActive = false, main = false }: { onlyActive?: boolean; main?: boolean }) {
  const me = useMe();
  const domain = siteDomain(me.site?.url);
  if (!isOwner(me) || me.support || !domain) return null;
  return <InviteCard key={`${me.client.id}|${domain}`} onlyActive={onlyActive} main={main} project={me.client.id} domain={domain} site={me.site!.url} engine={me.site!.engine} sender={senderLine(me)} client={me.platform_role === "client"} team={hasSection(me, "clients")} yandexNow={connectionMark(me)}
    shown={["yandex", "google"].map((p) => me.connections?.some((c) => c.provider === p && c.status === "connected") === true).join("|")} />;
}

/** shown: что /api/me говорит о Яндексе и Google (подключены ли). */
function InviteCard({ onlyActive, main, project, domain, site, sender, client, team, engine, yandexNow, shown }: { onlyActive: boolean; main: boolean; project: string; domain: string; site: string; engine: Engine; sender: string; client: boolean; team: boolean; yandexNow: string; shown: string }) {
  const api = useApi();
  const { refreshQuiet } = useSession();
  const [data, setData] = useState<AccessLink | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<"revoke" | "reissue" | "forget" | null>(null);
  const [showQr, setShowQr] = useState(false);
  const [showMessage, setShowMessage] = useState(false);
  const [busy, setBusy] = useState(false);
  // Сбой чтения снимает следующее удачное чтение, отказ на нажатие остается, пока человек не нажмет снова или не станет
  // видно, что действие все-таки прошло
  const [readError, setReadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [setup, setSetup] = useState<SiteSetup | null | "loading" | "failed">("loading");
  // Тип сайта для инструкции, вместе с движком, при котором его прочитали: переживает запуск настройки
  const [typed, setTyped] = useState<{ channel: SiteSetupChannel; engine: Engine } | null>(null);
  const [probing, setProbing] = useState(true); // узнаем, смотрели ли сайт, или смотрим его
  const [probes, setProbes] = useState(0); // сколько раз сайт осмотрели на этом экране: после каждого тип мог стать известен
  const [readProbes, setReadProbes] = useState(0); // после какого осмотра прочитана настройка
  const [notice, setNotice] = useState<string | null>(null);
  const [looking, setLooking] = useState(false); // смотрим сайт первый раз: от ответа зависит, предложим ли блог
  const [noBlog, setNoBlog] = useState(false); // сотрудник снял отметку: блог вместе со ссылкой не заводим
  const alive = useRef(false);
  const sequence = useRef(0);
  const working = useRef(false);
  const link = useRef<AccessLink | null>(null);
  const known = useRef<string | null>(null);
  const stale = useRef(false);
  const reread = useRef<() => Promise<void>>(async () => undefined);
  const shownNow = useRef(shown);
  shownNow.current = shown;
  const urlNow = useRef(url);
  urlNow.current = url;
  const telegram = useRef<AccessLink["telegram"]>(undefined);
  const card = useRef<HTMLElement>(null);
  const seen = useRef(false);

  // Переход по «Запросить доступ» с других экранов (#access-invite): показываем карточку и ставим на нее фокус.
  const { hash } = useLocation();
  useEffect(() => {
    if (hash !== "#access-invite") return;
    card.current?.focus({ preventScroll: true });
  }, [hash]);
  // прокрутку держит общий прием: сразу после перехода оболочка возвращает страницу в начало, и карточка уезжала вниз
  useHashAnchor("#access-invite", card, data !== null);

  function validScope() {
    return alive.current && activeProject() === project;
  }

  useEffect(() => {
    alive.current = true;
    const refresh = async () => {
      if (!validScope() || working.current || document.visibilityState === "hidden") return;
      const mine = ++sequence.current;
      try {
        const result = await api.getAccessLink();
        if (!validScope() || mine !== sequence.current) return;
        if (result.domain.toLowerCase() !== domain) throw new Error("domain");
        const before = link.current;
        link.current = result;
        if (!before || !sameLink(before, result)) {
          setUrl(null);
          setShowQr(false);
          setShowMessage(false);
          if (before) { // подтверждение и слова на экране были о прежней ссылке
            setConfirm(null);
            setError(null);
            setNotice(result.active ? "Действует новая ссылка, ее адреса в этом окне нет. Если он не открыт в другом окне, создайте еще одну: эта перестанет действовать." : null);
          }
        }
        // клиент подключил сервис, пока экран открыт: остальные строки «Подключений» берутся из me, перечитываем его
        const services = `${result.yandex === "connected"}|${result.google === "connected"}`;
        const connected = `${services}|${result.wordpress === "connected"}|${result.github?.status === "connected"}`;
        // первый ответ сверяем с me: клиент мог подтвердить доступ, пока экран загружался
        if (known.current === null ? services !== shownNow.current : known.current !== connected) stale.current = true;
        known.current = connected;
        // без смены экрана: сбой этого чтения не убирает карточку вместе с адресом ссылки, повторим в следующий раз
        if (stale.current) {
          stale.current = false;
          void refreshQuiet().then((done) => { if (!done) stale.current = true; });
        }
        // строка «Telegram-канал» стоит на том же экране и сама не опрашивает сервер
        if (telegram.current !== undefined && telegram.current !== result.telegram) window.dispatchEvent(new Event(TELEGRAM_CHANGED));
        telegram.current = result.telegram;
        setData(result);
        setReadError(null);
      } catch {
        if (validScope() && mine === sequence.current) setReadError("Не удалось узнать, что подключил клиент. Проверим снова через несколько секунд.");
      }
    };
    reread.current = refresh;
    void refresh();
    const interval = window.setInterval(() => void refresh(), 15000);
    const onVisible = () => { if (document.visibilityState === "visible") void refresh(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      alive.current = false;
      ++sequence.current;
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisible);
    };
    // Проект и домен фиксированы ключом компонента.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, project, domain]);

  useEffect(() => {
    const overwritten = () => setNotice("В буфере обмена могла остаться прежняя копия, в том числе ссылка другого сайта. Скопируйте ссылку этого сайта еще раз.");
    window.addEventListener(COPY_OVERWRITTEN, overwritten);
    return () => window.removeEventListener(COPY_OVERWRITTEN, overwritten);
  }, []);

  useEffect(() => {
    if (onlyActive) return;
    let live = true;
    setProbing(true);
    void firstProbe(api, site, (on) => { if (live) setLooking(on); }, () => live && activeProject() === project).then((fresh) => {
      if (!live) return;
      setProbing(false);
      if (!fresh) return;
      setProbes((n) => n + 1);
      void reread.current();
    });
    return () => {
      live = false;
    };
  }, [api, project, site, onlyActive]);

  // Настройка еще не запущена: согласие на нее дает эта же кнопка, список действий показан рядом. Не загрузилось:
  // выдаем только ссылку и говорим об этом.
  useEffect(() => {
    let live = true;
    const load = async () => {
      const got = await Promise.resolve().then(() => api.getSiteSetup()).catch(() => "failed" as const);
      if (!live) return;
      setSetup(got);
      if (got && got !== "failed") setTyped({ channel: got.channel, engine });
      setReadProbes(probes);
    };
    void load();
    const off = onSetupChanged("setup", () => void load());
    return () => {
      live = false;
      off();
    };
  }, [api, project, domain, yandexNow, engine, probes]);
  const plan = setup && typeof setup === "object" && setup.status === "off" && !setup.held ? setup : null;
  const actions = plan ? common(plan) : [];
  const consent = setup === "failed"
    ? <p className="small muted">Не удалось узнать, запущена ли настройка сайта. Ссылку можно выдать, а настройку запустите на этой же странице, в карточке «Настройка сайта».</p>
    : <>{plan?.blog_counter && <p className="small">{blogLag(plan)}</p>}<Consent title={plan?.yandex ? "Этой же кнопкой вы разрешаете нам:" : "Этой же кнопкой вы разрешаете нам, как только появится доступ к Яндексу:"} list={actions} /></>;

  const offer = data?.blog?.status === "offer" ? data.blog : null;
  const blogConsent = offer && <label className="small" data-blog-offer>
    <input type="checkbox" checked={!noBlog} disabled={busy} onChange={(event) => setNoBlog(!event.target.checked)} />{" "}
    Завести блог <strong>{offer.name}</strong>: статьи будут выходить там сами. По этой же ссылке клиент увидит, что добавить в настройки домена. Вместе с блогом вы разрешаете поставить на него счетчик Метрики сайта. Сайт на Тильде не изменится.
  </label>;

  // Ссылка уже у клиента, а сайт осмотрели позже: блог добавляем к ней же, новая не нужна
  async function addBlog(host: string) {
    if (!validScope() || working.current) return;
    working.current = true;
    ++sequence.current;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.addAccessBlog(domain, host);
      if (validScope()) setNotice("Блог заведен. Клиент увидит записи домена по той же ссылке: попросите его открыть ее еще раз.");
      void refreshQuiet().then((done) => { if (!done) stale.current = true; });
    } catch (e) {
      if (validScope()) setError(errorText(e));
    } finally {
      working.current = false;
      if (validScope()) setBusy(false);
    }
    void reread.current();
  }

  async function issue(forget = false) {
    if (!validScope() || working.current) return;
    working.current = true;
    ++sequence.current;
    setBusy(true);
    setError(null);
    setNotice(null);
    let failed = false;
    const blog = offer && !noBlog ? offer.host : undefined;
    const withBlog: [string?] = blog ? [blog] : [];
    try {
      const result = await api.issueAccessLink(domain, data?.id, forget, plan ? { version: plan.offer.version, actions: actions.map((a) => a.code) } : undefined, ...withBlog);
      if (!validScope()) return;
      const address = safeInviteUrl(result.url);
      if (result.domain.toLowerCase() !== domain || !result.active || !address) throw new Error("invalid");
      link.current = result;
      setData(result);
      setReadError(null);
      setUrl(address);
      setConfirm(null);
      setShowQr(false);
      setShowMessage(false);
      if (plan) setSetup(null); // настройка запущена, второй раз согласие не нужно
      setupChanged("invite");
      const made = !blog || result.blog?.host === blog && result.blog.status !== "offer";
      setNotice(`Ссылка готова. Скопируйте ее сейчас: после закрытия страницы понадобится новая.${made ? "" : " Блог завести не вышло: откройте шаг «Блог» в «Подключениях»."}`);
      if (blog) void refreshQuiet().then((done) => { if (!done) stale.current = true; }); // ответ «где выходят статьи» в me
    } catch (e) {
      if (e instanceof ApiRequestError && e.code === "consent_outdated") {
        const fresh = await api.getSiteSetup().catch(() => "failed" as const); // список действий изменился: показываем новый
        if (validScope()) {
          setSetup(fresh);
          if (fresh && fresh !== "failed") setTyped({ channel: fresh.channel, engine });
          setError("Список действий изменился. Прочитайте его и нажмите кнопку еще раз.");
        }
      } else if (validScope()) setError(e instanceof ApiRequestError ? errorText(e) : "Не удалось создать ссылку. Повторите попытку.");
      failed = true;
    } finally {
      working.current = false;
      if (validScope()) setBusy(false);
    }
    if (failed) void reread.current(); // ответ мог потеряться по дороге: сверяем, что вышло, сами не повторяем
  }

  async function revoke() {
    if (!validScope() || working.current) return;
    working.current = true;
    ++sequence.current;
    setBusy(true);
    setError(null);
    setNotice(null);
    let failed = false;
    try {
      const result = await api.revokeAccessLink(domain, data?.id);
      if (!validScope()) return;
      if (result.domain.toLowerCase() !== domain) throw new Error("domain");
      link.current = result;
      setData(result);
      setReadError(null);
      setUrl(null);
      setShowQr(false);
      setShowMessage(false);
      setConfirm(null);
      setupChanged("invite");
      setNotice("Ссылка отозвана. Уже подключенное продолжает работать.");
    } catch (e) {
      if (validScope()) setError(e instanceof ApiRequestError && e.code === "link_changed" ? errorText(e) : "Не удалось отозвать ссылку. Повторите попытку.");
      failed = true;
    } finally {
      working.current = false;
      if (validScope()) setBusy(false);
    }
    if (failed) void reread.current();
  }

  /** guide: копируем инструкцию, она одна на тип сайта и от смены ссылки клиента не устаревает. */
  async function copy(text: string, guide = false) {
    const from = link.current;
    // пока браузер копировал, ссылку могли сменить или отозвать: в буфере прежняя, отправлять ее клиенту нельзя
    const same = () => guide || from !== null && link.current !== null && sameLink(from, link.current);
    const n = ++copiesStarted;
    try {
      await navigator.clipboard.writeText(text);
      if (n < lastCopied.n && text !== lastCopied.text) {
        // карточка могла смениться: говорим той, что сейчас на экране
        window.dispatchEvent(new Event(COPY_OVERWRITTEN));
        return;
      }
      lastCopied = { n, text };
      if (validScope()) setNotice(same() ? "Скопировано." : `Скопирована прежняя ссылка, она уже не действует. Не отправляйте ее клиенту. ${
        !link.current?.active ? "Запросите доступы новой ссылкой."
          : urlNow.current ? "Скопируйте новую в этой карточке."
            : "Действует новая ссылка, ее адрес в том окне, где ее создали. Нет его, создайте еще одну: эта перестанет действовать."}`);
    } catch {
      if (validScope() && same()) {
        if (!guide) setShowMessage(true);
        setNotice(guide ? `Копирование недоступно. Скопируйте адрес вручную: ${text}` : "Копирование недоступно. Выделите текст и скопируйте вручную.");
      }
    }
  }

  // Ссылки нет и сервис не подключен: об этом уже говорит список подключений выше.
  const said = (status: string) => !data?.active && status === "missing";
  const rows = data ? [
    said(data.yandex) && !data.reasons?.yandex ? null : `Яндекс: ${stateText(data, "yandex")}`,
    noGoogle(data) || said(data.google) && !data.reasons?.google ? null : `Google: ${stateText(data, "google")}`,
    !data.wordpress || said(data.wordpress) ? null : `Сайт на WordPress: ${wordpressText(data)}`,
    !data.github || said(data.github.status) ? null : `Сайт на GitHub: ${githubText(data.github, data.active)}`,
    !data.blog || data.blog.status === "offer" || !data.active && data.blog.status === "pending" ? null : `Блог ${data.blog.name}: ${blogText(data.blog.status, data.active)}`,
    ...socialRows(data),
    // клиент ответил без Telegram: ждать от него канал незачем
    !data.telegram || said(data.telegram) || (data.social?.chosen && !data.social.chosen.includes("tg") && data.telegram === "pending") ? null
      : `Telegram-канал: ${TELEGRAM[data.telegram] ?? "нет данных"}${data.telegram_channel ? `, «${data.telegram_channel}». Проверьте, что это канал клиента` : ""}`,
  ].filter((row): row is string => row !== null) : [];

  const asks = ["Яндекс", data?.google_available !== false && "Google", (data?.wordpress || data?.github) && "сайт", data?.social ? "соцсети" : data?.telegram && "Telegram-канал"].filter(Boolean);

  const nextGithub = githubNext(data?.github, team);

  // пока тип сайта выясняем, сообщение с чужой инструкцией не отдаем
  const typing = setup === "loading" || !onlyActive && (probing || readProbes < probes);
  // движок сменили, а настройку перечитать не вышло: прежний тип уже неверен
  const channel = typed?.engine === engine ? typed.channel : engineChannel(engine);
  const guide = connectGuideUrl(channel);
  const message = url ? invitationMessage(sender, domain, url, guide) : "";

  if (!onlyActive || data?.active) seen.current = true;
  if (!seen.current) {
    // есть ли действующая ссылка, неизвестно: говорим об этом, новую не предлагаем
    if (!readError || data) return null;
    return <section id="access-invite" className="card stack" aria-label="Ссылка для подключения">
      <p role="alert">Не удалось проверить, действует ли ссылка на подключение сайта. Проверим снова через несколько секунд.</p>
      <div className="row"><button type="button" className="btn" onClick={() => void reread.current()}>Проверить еще раз</button></div>
    </section>;
  }
  return <section ref={card} id="access-invite" tabIndex={-1} className="card stack" aria-labelledby="access-invite-title">
    <h2 id="access-invite-title">Запросить доступы у клиента</h2>
    <p>Сайт: <strong>{decodeHost(domain)}</strong>.{!data?.active && <> Отправьте клиенту одну ссылку: он подключит {asks.length > 1 ? `${asks.slice(0, -1).join(", ")} и ` : ""}{asks[asks.length - 1]}. Регистрация и пароли не нужны.</>}</p>
    {client && <p className="small muted" data-asker>На странице по ссылке будет сказано, кто просит доступ: ваша почта или логин с маской и название проекта. Название, которое совпадает с вашим именем или логином либо содержит почту, не покажем.</p>}
    {error && <p role="alert">{error}</p>}
    {readError && <p role="alert">{readError}</p>}
    {notice && <p role="status">{notice}</p>}
    {!data && !readError && <p role="status">Проверяем…</p>}
    {data && <>
      {!typing && <div className="row small" data-connect-guide>
        <span>{siteKindText(channel, engine) ?? <>Не знаем, на чем сделан сайт, инструкция общая. Знаете: <Link to="/connect?step=site">укажите</Link></>}. <a href={guide} target="_blank" rel="noopener noreferrer">Инструкция клиенту</a> уже в сообщении.</span>
        <button type="button" className="btn sm" onClick={() => void copy(guide, true)}>Скопировать инструкцию</button>
      </div>}
      {rows.length > 0 && <ul>{rows.map((row) => <li key={row}>{row}</li>)}</ul>}
      {endedText(data) && !(notice && data.ended === "revoked") && <p>{endedText(data)}</p>}
      {nextGithub && <p className="small" data-github-next>
        {nextGithub.text}{" "}
        <Link to={nextGithub.link === "client" ? `/admin/clients/${encodeURIComponent(project)}` : "/connect?step=access"}>{nextGithub.link === "client" ? "Открыть карточку клиента" : "Открыть «Подключение блога»"}</Link>
      </p>}
      {data.google_missing && data.google_available !== false && <p className="small" data-google-missing>
        В аккаунте клиента этого сайта нет. Google необязателен, остальное работает и без него. Чтобы видеть запросы из Google, сайт нужно один раз добавить в Search Console: подключите Google своим рабочим аккаунтом, дальше покажем шаги. <Link to="/connect?step=google">Добавить сайт в Google</Link>
      </p>}
      {googleNotes(data).length > 0 && <div className="stack small" data-google-notes>
        {googleNotes(data).map((note) => <p key={note}>{note}</p>)}
        <p><Link to="/connect?step=google">Открыть выбор Google</Link></p>
      </div>}
      {data.active && data.expires_at && <p className="small muted">Ссылка действует до {new Date(data.expires_at).toLocaleString("ru-RU", { dateStyle: "long", timeStyle: "short" })}.</p>}
      {data.active && !url && <p className="small muted">Ссылку показываем один раз. Если она потерялась, создайте новую: прежняя перестанет действовать.</p>}
      {url && data.active && <>
        <label className="field"><span className="label">Ссылка для клиента</span><input className="input" readOnly value={url} onFocus={(event) => event.currentTarget.select()} /></label>
        <div className="row">
          <button type="button" className="btn" disabled={typing} onClick={() => void copy(message)}>Скопировать сообщение</button>
          <button type="button" className="btn" onClick={() => void copy(url)}>Скопировать ссылку</button>
          <button type="button" className="btn" aria-expanded={showQr} onClick={() => setShowQr(!showQr)}>{showQr ? "Скрыть QR-код" : "Показать QR-код"}</button>
          <button type="button" className="btn" disabled={typing} aria-expanded={showMessage} onClick={() => setShowMessage(!showMessage)}>{showMessage ? "Скрыть текст" : "Текст сообщения"}</button>
        </div>
        {showQr && <InviteQr url={url} />}
        {showMessage && !typing && <textarea className="input" readOnly rows={9} aria-label="Сообщение клиенту" value={message} onFocus={(event) => event.currentTarget.select()} />}
      </>}
      {looking && <p className="small muted" role="status">Проверяем сайт, обычно до полуминуты: на чем он сделан и есть ли на нем свой блог.{url ? " Затем сообщение клиенту будет готово." : ""}</p>}
      {!confirm && data.active && offer && <div className="stack" data-blog-add>
        <p className="small">Статьям пока негде выходить. Заведите блог <strong>{offer.name}</strong>: записи домена клиент увидит по этой же ссылке. Вместе с блогом вы разрешаете поставить на него счетчик Метрики сайта. Сайт на Тильде не изменится.</p>
        <div className="row"><button type="button" className="btn" disabled={busy} onClick={() => void addBlog(offer.host)}>Завести блог</button></div>
      </div>}
      {!confirm && !data.active && <>{consent}{blogConsent}</>}
      {!confirm && <div className="row">
        {data.active
          ? <button type="button" className="btn" disabled={busy} onClick={() => setConfirm("reissue")}>Создать новую ссылку</button>
          : <button type="button" className={main ? "btn primary" : "btn"} disabled={busy || setup === "loading"} onClick={() => void issue()}>{busy ? "Создаем…" : "Запросить доступы"}</button>}
        {data.active && data.reasons?.yandex === "saved" && <button type="button" className="btn" disabled={busy} onClick={() => setConfirm("forget")}>Прежнего аккаунта больше нет</button>}
        {data.active && <button type="button" className="btn" disabled={busy} onClick={() => setConfirm("revoke")}>Отозвать ссылку</button>}
      </div>}
      {confirm && <div className="stack" role="group" aria-label="Подтверждение">
        <p>{CONFIRM[confirm]}</p>
        {confirm !== "revoke" && <>{consent}{blogConsent}</>}
        <div className="row">
          <button type="button" className="btn primary" disabled={busy || (confirm !== "revoke" && setup === "loading")} onClick={() => void (confirm === "revoke" ? revoke() : issue(confirm === "forget"))}>{confirm === "revoke" ? "Да, отозвать" : "Да, создать"}</button>
          <button type="button" className="btn ghost" disabled={busy} onClick={() => setConfirm(null)}>Отмена</button>
        </div>
      </div>}
    </>}
  </section>;
}
